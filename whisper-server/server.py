"""
Whisper Transcription Server
Runs on Windows Gaming PC with GTX 1650

Threading model:
- Flask runs with threaded=True
- /health, /status, /metrics always respond quickly
- /transcribe blocks but doesn't prevent other endpoints
"""

import os
import tempfile
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from transcribe import transcribe_audio, get_system_info

# Status state - tracks current processing state
status_lock = threading.Lock()
current_status = {
    "state": "idle",           # idle | receiving | processing | error
    "stage": None,             # loading | transcribing | aligning | diarizing
    "file": None,
    "file_size_bytes": None,
    "audio_duration_seconds": None,
    "bytes_received": 0,
    "bytes_total": 0,
    "started_at": None,
    "error": None,
    "last_completed": None,    # info about last completed transcription
}

# Metrics counters - for Prometheus
metrics_lock = threading.Lock()
METRICS_FILE = "/data/metrics.json"  # Persistent storage

def load_metrics():
    """Load metrics from file if exists"""
    import json
    default = {
        "transcriptions_total": 0,
        "transcriptions_failed": 0,
        "audio_seconds_total": 0.0,
        "processing_seconds_total": 0.0,
        "last_realtime_factor": 0.0,
        "last_duration_seconds": 0.0,
        "last_processing_seconds": 0.0,
        "currently_processing": 0,
        "start_time": time.time(),
    }
    try:
        with open(METRICS_FILE, 'r') as f:
            saved = json.load(f)
            # Merge saved counters with defaults (keep counters, reset gauges)
            default["transcriptions_total"] = saved.get("transcriptions_total", 0)
            default["transcriptions_failed"] = saved.get("transcriptions_failed", 0)
            default["audio_seconds_total"] = saved.get("audio_seconds_total", 0.0)
            default["processing_seconds_total"] = saved.get("processing_seconds_total", 0.0)
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return default

def save_metrics():
    """Save metrics to file"""
    import json
    import os
    os.makedirs(os.path.dirname(METRICS_FILE), exist_ok=True)
    with open(METRICS_FILE, 'w') as f:
        json.dump(metrics, f)

ERRORS_FILE = "/data/errors.json"

def log_error(filename: str, error: str):
    """Log error to file for Loki/Grafana"""
    import json
    import os
    from datetime import datetime

    os.makedirs(os.path.dirname(ERRORS_FILE), exist_ok=True)

    # Load existing errors
    errors = []
    try:
        with open(ERRORS_FILE, 'r') as f:
            errors = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    # Append new error (keep last 100)
    errors.append({
        "timestamp": datetime.now().isoformat(),
        "file": filename,
        "error": error
    })
    errors = errors[-100:]  # Keep last 100

    with open(ERRORS_FILE, 'w') as f:
        json.dump(errors, f, indent=2)

metrics = load_metrics()

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app)

# Config
MAX_CONTENT_LENGTH = 5 * 1024 * 1024 * 1024  # 5GB max file size
app.config['MAX_CONTENT_LENGTH'] = MAX_CONTENT_LENGTH

ALLOWED_EXTENSIONS = {'.mp4', '.mkv', '.webm', '.mp3', '.wav', '.m4a', '.ogg', '.flac', '.avi', '.mov'}


def allowed_file(filename):
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint - always responds quickly"""
    info = get_system_info()
    with status_lock:
        state = current_status["state"]
        stage = current_status["stage"]

    response = {"status": "ok", "state": state, **info}
    if state == "processing" and stage:
        response["stage"] = stage
    return jsonify(response)


@app.route('/errors', methods=['GET'])
def get_errors():
    """Get recent transcription errors"""
    import json
    try:
        with open(ERRORS_FILE, 'r') as f:
            errors = json.load(f)
        return jsonify(errors)
    except (FileNotFoundError, json.JSONDecodeError):
        return jsonify([])


@app.route('/transcribe', methods=['POST'])
def transcribe():
    """
    Transcribe audio/video file

    POST /transcribe
    - file: multipart file upload
    - diarize: bool (default: true) - enable speaker diarization
    - language: str (default: auto) - force language code (e.g., 'en', 'pt')

    Returns JSON with transcription, segments, and speaker info
    """

    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files['file']

    if file.filename == '':
        return jsonify({"error": "No file selected"}), 400

    if not allowed_file(file.filename):
        return jsonify({
            "error": f"File type not allowed. Supported: {', '.join(ALLOWED_EXTENSIONS)}"
        }), 400

    # Get options
    diarize = request.form.get('diarize', 'true').lower() == 'true'
    language = request.form.get('language', None)
    if language == 'auto':
        language = None

    # Get content length for progress tracking
    content_length = request.content_length or 0

    logger.info(f"Receiving file: {file.filename} (diarize={diarize}, language={language})")

    # Update status: receiving
    with status_lock:
        current_status["state"] = "receiving"
        current_status["file"] = file.filename
        current_status["bytes_total"] = content_length
        current_status["bytes_received"] = 0
        current_status["started_at"] = datetime.now().isoformat()
        current_status["error"] = None

    # Save to temp file
    temp_dir = tempfile.mkdtemp()
    temp_path = Path(temp_dir) / file.filename

    try:
        file.save(temp_path)
        file_size = temp_path.stat().st_size
        logger.info(f"Saved to temp: {temp_path} ({file_size / 1024 / 1024:.1f} MB)")

        # Update status: processing
        with status_lock:
            current_status["state"] = "processing"
            current_status["bytes_received"] = file_size
            current_status["file_size_bytes"] = file_size

        # Track processing start (set to 1, not increment, to avoid counter drift)
        with metrics_lock:
            metrics["currently_processing"] = 1

        # Status callback for stage updates
        def on_stage_change(stage: str):
            with status_lock:
                current_status["stage"] = stage
            logger.info(f"Stage: {stage}")

        # Transcribe
        result = transcribe_audio(
            str(temp_path),
            diarize=diarize,
            language=language,
            status_callback=on_stage_change
        )

        logger.info(f"Transcription complete: {len(result['segments'])} segments")

        # Update metrics on success
        with metrics_lock:
            metrics["currently_processing"] = 0
            metrics["transcriptions_total"] += 1
            metrics["audio_seconds_total"] += result.get("duration", 0)
            metrics["processing_seconds_total"] += result.get("processing_time", 0)
            metrics["last_duration_seconds"] = result.get("duration", 0)
            metrics["last_processing_seconds"] = result.get("processing_time", 0)
            metrics["last_realtime_factor"] = result.get("realtime_factor", 0)
            save_metrics()  # Persist counters

        # Update status: idle with last completed info
        with status_lock:
            current_status["state"] = "idle"
            current_status["stage"] = None
            current_status["last_completed"] = {
                "file": file.filename,
                "finished_at": datetime.now().isoformat(),
                "audio_duration_seconds": result.get("duration", 0),
                "processing_time_seconds": result.get("processing_time", 0),
            }
            current_status["file"] = None
            current_status["file_size_bytes"] = None
            current_status["audio_duration_seconds"] = None

        return jsonify(result)

    except Exception as e:
        logger.error(f"Transcription failed: {e}", exc_info=True)
        with metrics_lock:
            metrics["currently_processing"] = 0
            metrics["transcriptions_failed"] += 1
            save_metrics()  # Persist counters

        # Log error details for Loki
        log_error(file.filename if file else "unknown", str(e))

        # Update status: error
        with status_lock:
            current_status["state"] = "error"
            current_status["stage"] = None
            current_status["error"] = str(e)

        return jsonify({"error": str(e)}), 500

    finally:
        # Cleanup temp file
        try:
            if temp_path.exists():
                temp_path.unlink()
            os.rmdir(temp_dir)
        except Exception as e:
            logger.warning(f"Cleanup failed: {e}")


@app.route('/status', methods=['GET'])
def status():
    """Detailed current state for dashboards - always responds quickly"""
    with status_lock:
        state = current_status["state"]
        response = {"state": state}

        if state == "idle":
            # Include last completed info
            if current_status["last_completed"]:
                response["last_completed"] = current_status["last_completed"]
            # Include totals
            with metrics_lock:
                response["totals"] = {
                    "transcriptions": metrics["transcriptions_total"],
                    "failed": metrics["transcriptions_failed"],
                    "audio_seconds": metrics["audio_seconds_total"],
                }

        elif state == "receiving":
            response["file"] = current_status["file"]
            response["bytes_received"] = current_status["bytes_received"]
            response["bytes_total"] = current_status["bytes_total"]
            response["started_at"] = current_status["started_at"]

        elif state == "processing":
            response["stage"] = current_status["stage"]
            response["file"] = current_status["file"]
            response["file_size_bytes"] = current_status["file_size_bytes"]
            response["started_at"] = current_status["started_at"]

        elif state == "error":
            response["file"] = current_status["file"]
            response["error"] = current_status["error"]

    return jsonify(response)


@app.route('/metrics', methods=['GET'])
def prometheus_metrics():
    """Prometheus metrics endpoint - counter metrics only (no GPU/CUDA calls)"""
    info = get_system_info()

    # Get current stage and upload info
    with status_lock:
        state = current_status.get("state", "idle")
        stage = current_status.get("stage")
        upload_bytes_received = current_status.get("bytes_received") or 0
        upload_bytes_total = current_status.get("bytes_total") or 0
        current_file_bytes = current_status.get("file_size_bytes") or 0

    # Stage: 0=idle, 1=receiving, 2=loading, 3=transcribing, 4=aligning, 5=diarizing
    if state == "receiving":
        stage_num = 1
    elif state == "processing":
        stage_map = {"loading": 2, "transcribing": 3, "aligning": 4, "diarizing": 5}
        stage_num = stage_map.get(stage, 2)
    else:
        stage_num = 0  # idle

    with metrics_lock:
        uptime = time.time() - metrics["start_time"]

        lines = [
            "# HELP whisper_server_info Whisper server information",
            "# TYPE whisper_server_info gauge",
            f'whisper_server_info{{model="{info.get("model", "unknown")}",device="{info.get("device", "unknown")}",gpu="{info.get("gpu", "none")}"}} 1',
            "",
            "# HELP whisper_server_uptime_seconds Server uptime in seconds",
            "# TYPE whisper_server_uptime_seconds counter",
            f"whisper_server_uptime_seconds {uptime:.2f}",
            "",
            "# HELP whisper_transcriptions_total Total transcriptions completed",
            "# TYPE whisper_transcriptions_total counter",
            f"whisper_transcriptions_total {metrics['transcriptions_total']}",
            "",
            "# HELP whisper_transcriptions_failed_total Total transcriptions failed",
            "# TYPE whisper_transcriptions_failed_total counter",
            f"whisper_transcriptions_failed_total {metrics['transcriptions_failed']}",
            "",
            "# HELP whisper_audio_seconds_total Total audio seconds processed",
            "# TYPE whisper_audio_seconds_total counter",
            f"whisper_audio_seconds_total {metrics['audio_seconds_total']:.2f}",
            "",
            "# HELP whisper_processing_seconds_total Total processing seconds",
            "# TYPE whisper_processing_seconds_total counter",
            f"whisper_processing_seconds_total {metrics['processing_seconds_total']:.2f}",
            "",
            "# HELP whisper_currently_processing Number of files currently being processed",
            "# TYPE whisper_currently_processing gauge",
            f"whisper_currently_processing {metrics['currently_processing']}",
            "",
            "# HELP whisper_current_stage Current stage (0=idle,1=receiving,2=loading,3=transcribing,4=aligning,5=diarizing)",
            "# TYPE whisper_current_stage gauge",
            f"whisper_current_stage {stage_num}",
            "",
            "# HELP whisper_upload_bytes_received Bytes received during current upload",
            "# TYPE whisper_upload_bytes_received gauge",
            f"whisper_upload_bytes_received {upload_bytes_received}",
            "",
            "# HELP whisper_upload_bytes_total Total bytes expected for current upload",
            "# TYPE whisper_upload_bytes_total gauge",
            f"whisper_upload_bytes_total {upload_bytes_total}",
            "",
            "# HELP whisper_current_file_bytes Size of file currently being processed",
            "# TYPE whisper_current_file_bytes gauge",
            f"whisper_current_file_bytes {current_file_bytes}",
            "",
            "# HELP whisper_last_realtime_factor Realtime factor of last transcription",
            "# TYPE whisper_last_realtime_factor gauge",
            f"whisper_last_realtime_factor {metrics['last_realtime_factor']:.2f}",
            "",
            "# HELP whisper_last_duration_seconds Duration of last transcribed file",
            "# TYPE whisper_last_duration_seconds gauge",
            f"whisper_last_duration_seconds {metrics['last_duration_seconds']:.2f}",
            "",
            "# HELP whisper_last_processing_seconds Processing time of last transcription",
            "# TYPE whisper_last_processing_seconds gauge",
            f"whisper_last_processing_seconds {metrics['last_processing_seconds']:.2f}",
            "",
        ]

    # Add VRAM metrics if available (from get_system_info)
    vram_total = info.get("vram_total", "").replace("GB", "")
    vram_free = info.get("vram_free", "").replace("GB", "")
    if vram_total and vram_free:
        try:
            vram_total_gb = float(vram_total)
            vram_free_gb = float(vram_free)
            vram_used_gb = vram_total_gb - vram_free_gb
            lines.extend([
                "# HELP whisper_vram_total_bytes Total GPU VRAM in bytes",
                "# TYPE whisper_vram_total_bytes gauge",
                f"whisper_vram_total_bytes {vram_total_gb * 1024**3:.0f}",
                "",
                "# HELP whisper_vram_used_bytes GPU VRAM currently used in bytes",
                "# TYPE whisper_vram_used_bytes gauge",
                f"whisper_vram_used_bytes {vram_used_gb * 1024**3:.0f}",
                "",
            ])
        except ValueError:
            pass  # Skip if parsing fails

    return Response("\n".join(lines) + "\n", mimetype="text/plain")


if __name__ == '__main__':
    logger.info("Starting Whisper Transcription Server...")
    info = get_system_info()
    logger.info(f"System: {info}")

    # Run server with threading enabled
    # /health, /status, /metrics stay responsive during transcription
    app.run(
        host='0.0.0.0',
        port=9000,
        threaded=True
    )
