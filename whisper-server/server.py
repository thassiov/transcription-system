"""
Whisper Transcription Server
Runs on Windows Gaming PC with GTX 1650
"""

import os
import tempfile
import logging
import threading
import time
from pathlib import Path
from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from transcribe import transcribe_audio, get_system_info
import torch

# Metrics state
metrics_lock = threading.Lock()
metrics = {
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
    """Health check endpoint"""
    info = get_system_info()
    return jsonify({
        "status": "ok",
        **info
    })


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
    
    logger.info(f"Received file: {file.filename} (diarize={diarize}, language={language})")
    
    # Save to temp file
    temp_dir = tempfile.mkdtemp()
    temp_path = Path(temp_dir) / file.filename
    
    try:
        file.save(temp_path)
        logger.info(f"Saved to temp: {temp_path} ({temp_path.stat().st_size / 1024 / 1024:.1f} MB)")

        # Track processing start
        with metrics_lock:
            metrics["currently_processing"] += 1

        # Transcribe
        result = transcribe_audio(
            str(temp_path),
            diarize=diarize,
            language=language
        )

        logger.info(f"Transcription complete: {len(result['segments'])} segments")

        # Update metrics on success
        with metrics_lock:
            metrics["currently_processing"] -= 1
            metrics["transcriptions_total"] += 1
            metrics["audio_seconds_total"] += result.get("duration", 0)
            metrics["processing_seconds_total"] += result.get("processing_time", 0)
            metrics["last_duration_seconds"] = result.get("duration", 0)
            metrics["last_processing_seconds"] = result.get("processing_time", 0)
            metrics["last_realtime_factor"] = result.get("realtime_factor", 0)

        return jsonify(result)

    except Exception as e:
        logger.error(f"Transcription failed: {e}", exc_info=True)
        with metrics_lock:
            metrics["currently_processing"] -= 1
            metrics["transcriptions_failed"] += 1
        return jsonify({"error": str(e)}), 500
    
    finally:
        # Cleanup temp file
        try:
            if temp_path.exists():
                temp_path.unlink()
            os.rmdir(temp_dir)
        except Exception as e:
            logger.warning(f"Cleanup failed: {e}")


@app.route('/transcribe/status', methods=['GET'])
def status():
    """Check if server is busy (for future queue implementation)"""
    with metrics_lock:
        return jsonify({
            "busy": metrics["currently_processing"] > 0,
            "queue_length": 0,
            "currently_processing": metrics["currently_processing"]
        })


@app.route('/metrics', methods=['GET'])
def prometheus_metrics():
    """Prometheus metrics endpoint"""
    info = get_system_info()

    # GPU memory stats
    gpu_total = 0
    gpu_used = 0
    gpu_free = 0
    if torch.cuda.is_available():
        props = torch.cuda.get_device_properties(0)
        gpu_total = props.total_memory
        gpu_used = torch.cuda.memory_allocated()
        gpu_free = gpu_total - gpu_used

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
            "# HELP whisper_gpu_memory_total_bytes Total GPU memory in bytes",
            "# TYPE whisper_gpu_memory_total_bytes gauge",
            f"whisper_gpu_memory_total_bytes {gpu_total}",
            "",
            "# HELP whisper_gpu_memory_used_bytes Used GPU memory in bytes",
            "# TYPE whisper_gpu_memory_used_bytes gauge",
            f"whisper_gpu_memory_used_bytes {gpu_used}",
            "",
            "# HELP whisper_gpu_memory_free_bytes Free GPU memory in bytes",
            "# TYPE whisper_gpu_memory_free_bytes gauge",
            f"whisper_gpu_memory_free_bytes {gpu_free}",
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

    return Response("\n".join(lines) + "\n", mimetype="text/plain")


if __name__ == '__main__':
    logger.info("Starting Whisper Transcription Server...")
    info = get_system_info()
    logger.info(f"System: {info}")
    
    # Run server
    app.run(
        host='0.0.0.0',
        port=9000,
        threaded=False  # Single-threaded to avoid GPU conflicts
    )
