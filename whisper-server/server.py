"""
Whisper Transcription Server

Threading model:
- Flask runs with threaded=True so /health, /status, /metrics always respond.
- /transcribe is serialised by _transcribe_semaphore (one GPU, one job).
  A second simultaneous request receives HTTP 503 immediately.
- All shared state is protected by fine-grained locks.

Environment variables:
  WHISPER_MODEL          WhisperX model size (default: small)
  WHISPER_BATCH_SIZE     Batch size for transcription (default: 4)
  WHISPER_MODEL_TTL      Seconds to keep model warm after last use (default: 300)
  HF_TOKEN               HuggingFace token for diarization
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, request
from flask_cors import CORS

from transcribe import clear_gpu_memory, get_system_info, transcribe_audio

# ---------------------------------------------------------------------------
# Logging — structured JSON for Loki
# ---------------------------------------------------------------------------


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:  # noqa: D102
        payload = {
            "ts": datetime.utcfromtimestamp(record.created).isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)


_setup_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(__name__)
CORS(app)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024 * 1024  # 5 GB

ALLOWED_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mp3", ".wav", ".m4a",
    ".ogg", ".flac", ".avi", ".mov",
}

# ---------------------------------------------------------------------------
# Concurrency guard — exactly one transcription at a time (C1)
# ---------------------------------------------------------------------------

_transcribe_semaphore = threading.Semaphore(1)

# ---------------------------------------------------------------------------
# Request state
# ---------------------------------------------------------------------------

_status_lock = threading.Lock()
_status: dict = {
    "state": "idle",         # idle | receiving | processing | error
    "stage": None,           # loading | transcribing | aligning | diarizing
    "file": None,
    "file_size_bytes": None,
    "bytes_received": 0,
    "bytes_total": 0,
    "started_at": None,
    "error": None,
    "last_completed": None,
}

# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

_metrics_lock = threading.Lock()
_METRICS_FILE = Path(os.environ.get("METRICS_FILE", "/data/metrics.json"))
_ERRORS_FILE = Path(os.environ.get("ERRORS_FILE", "/data/errors.json"))
_server_start_time = time.time()


def _load_metrics() -> dict:
    default: dict = {
        "transcriptions_total": 0,
        "transcriptions_failed": 0,
        "audio_seconds_total": 0.0,
        "processing_seconds_total": 0.0,
        "last_realtime_factor": 0.0,
        "last_duration_seconds": 0.0,
        "last_processing_seconds": 0.0,
        "currently_processing": 0,
    }
    try:
        saved = json.loads(_METRICS_FILE.read_text())
        for key in ("transcriptions_total", "transcriptions_failed",
                    "audio_seconds_total", "processing_seconds_total"):
            default[key] = saved.get(key, default[key])
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return default


def _save_metrics(snapshot: dict) -> None:
    """Persist metrics to disk. Call *outside* _metrics_lock."""
    try:
        _METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _METRICS_FILE.write_text(json.dumps(snapshot))
    except OSError as exc:
        logger.error("Failed to persist metrics: %s", exc)


def _log_error(filename: str, error: str) -> None:
    """Append an error record. Thread-safe via its own file write."""
    try:
        _ERRORS_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            errors: list = json.loads(_ERRORS_FILE.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            errors = []
        errors.append({
            "timestamp": datetime.now().isoformat(),
            "file": filename,
            "error": error,
        })
        _ERRORS_FILE.write_text(json.dumps(errors[-100:], indent=2))
    except OSError as exc:
        logger.error("Failed to log error record: %s", exc)


_metrics = _load_metrics()

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _allowed(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


@app.route("/health", methods=["GET"])
def health_check() -> Response:
    """Always responds quickly — safe to call during transcription."""
    info = get_system_info()
    with _status_lock:
        state = _status["state"]
        stage = _status["stage"]
    body: dict = {"status": "ok", "state": state, **info}
    if state == "processing" and stage:
        body["stage"] = stage
    return jsonify(body)


@app.route("/errors", methods=["GET"])
def get_errors() -> Response:
    try:
        return jsonify(json.loads(_ERRORS_FILE.read_text()))
    except (FileNotFoundError, json.JSONDecodeError):
        return jsonify([])


@app.route("/status", methods=["GET"])
def status() -> Response:
    """Detailed current state. Always responds quickly."""
    with _status_lock:
        state = _status["state"]
        resp: dict = {"state": state}
        if state == "idle":
            if _status["last_completed"]:
                resp["last_completed"] = _status["last_completed"]
            with _metrics_lock:
                resp["totals"] = {
                    "transcriptions": _metrics["transcriptions_total"],
                    "failed": _metrics["transcriptions_failed"],
                    "audio_seconds": _metrics["audio_seconds_total"],
                }
        elif state == "receiving":
            resp["file"] = _status["file"]
            resp["bytes_received"] = _status["bytes_received"]
            resp["bytes_total"] = _status["bytes_total"]
            resp["started_at"] = _status["started_at"]
        elif state == "processing":
            resp["stage"] = _status["stage"]
            resp["file"] = _status["file"]
            resp["file_size_bytes"] = _status["file_size_bytes"]
            resp["started_at"] = _status["started_at"]
        elif state == "error":
            resp["file"] = _status["file"]
            resp["error"] = _status["error"]
    return jsonify(resp)


@app.route("/transcribe", methods=["POST"])
def transcribe() -> Response:
    """
    Transcribe an audio/video file.

    Form fields
    -----------
    file        : multipart file (required)
    diarize     : "true" | "false"  (default "true")
    language    : BCP-47 code or "auto"  (default auto)
    mode        : "stt" | "batch"  (default "batch")
                  In "stt" mode alignment and diarization are skipped for
                  minimum latency; ideal for voice-to-text from the Android app.
    """
    # --- Validation --------------------------------------------------------
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No file selected"}), 400
    if not _allowed(file.filename):
        return jsonify({
            "error": f"File type not allowed. Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        }), 400

    # --- Concurrency guard (C1) -------------------------------------------
    acquired = _transcribe_semaphore.acquire(blocking=False)
    if not acquired:
        with _status_lock:
            current_state = _status["state"]
            current_file = _status["file"]
        logger.warning(
            "Rejected concurrent /transcribe request for '%s' (server busy: %s)",
            file.filename, current_state,
        )
        return jsonify({
            "error": "Server busy — one transcription at a time",
            "state": current_state,
            "current_file": current_file,
        }), 503

    # --- Parse options -----------------------------------------------------
    mode = request.form.get("mode", "batch").lower()
    stt_mode = mode == "stt"
    diarize = not stt_mode and request.form.get("diarize", "true").lower() == "true"
    align = not stt_mode
    language = request.form.get("language") or None
    if language == "auto":
        language = None

    content_length = request.content_length or 0
    filename = file.filename

    logger.info(
        "Transcription request: file=%s mode=%s diarize=%s align=%s language=%s size=%d",
        filename, mode, diarize, align, language, content_length,
    )

    temp_dir: str = tempfile.mkdtemp()
    try:
        # --- Update status: receiving -------------------------------------
        with _status_lock:
            _status.update({
                "state": "receiving",
                "file": filename,
                "bytes_total": content_length,
                "bytes_received": 0,
                "started_at": datetime.now().isoformat(),
                "error": None,
                "stage": None,
            })

        temp_path = Path(temp_dir) / filename
        file.save(temp_path)
        file_size = temp_path.stat().st_size
        logger.info("Saved to temp: %s (%.1f MB)", temp_path, file_size / 1_048_576)

        # --- Update status: processing ------------------------------------
        with _status_lock:
            _status["state"] = "processing"
            _status["bytes_received"] = file_size
            _status["file_size_bytes"] = file_size

        with _metrics_lock:
            _metrics["currently_processing"] = 1

        def on_stage(stage: str) -> None:
            with _status_lock:
                _status["stage"] = stage

        # --- Transcribe ---------------------------------------------------
        result = transcribe_audio(
            str(temp_path),
            diarize=diarize,
            language=language,
            align=align,
            status_callback=on_stage,
        )

        logger.info(
            "Transcription complete: segments=%d duration=%.1fs rtf=%.2f",
            len(result["segments"]), result["duration"], result["realtime_factor"],
        )

        # --- Update metrics -----------------------------------------------
        with _metrics_lock:
            _metrics["currently_processing"] = 0
            _metrics["transcriptions_total"] += 1
            _metrics["audio_seconds_total"] += result.get("duration", 0)
            _metrics["processing_seconds_total"] += result.get("processing_time", 0)
            _metrics["last_duration_seconds"] = result.get("duration", 0)
            _metrics["last_processing_seconds"] = result.get("processing_time", 0)
            _metrics["last_realtime_factor"] = result.get("realtime_factor", 0)
            snapshot = dict(_metrics)
        _save_metrics(snapshot)  # I/O outside lock (M3)

        with _status_lock:
            _status.update({
                "state": "idle",
                "stage": None,
                "file": None,
                "file_size_bytes": None,
                "last_completed": {
                    "file": filename,
                    "finished_at": datetime.now().isoformat(),
                    "audio_duration_seconds": result.get("duration", 0),
                    "processing_time_seconds": result.get("processing_time", 0),
                },
            })

        return jsonify(result)

    except Exception as exc:
        logger.error("Transcription failed for '%s': %s", filename, exc, exc_info=True)

        with _metrics_lock:
            _metrics["currently_processing"] = 0
            _metrics["transcriptions_failed"] += 1
            snapshot = dict(_metrics)
        _save_metrics(snapshot)

        _log_error(filename, str(exc))

        with _status_lock:
            _status.update({
                "state": "error",
                "stage": None,
                "error": str(exc),
            })

        return jsonify({"error": str(exc)}), 500

    finally:
        # Release the concurrency guard *before* temp cleanup so the next
        # request is not delayed by disk I/O.
        _transcribe_semaphore.release()

        # Always clean up temp directory (M1)
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.route("/metrics", methods=["GET"])
def prometheus_metrics() -> Response:
    """Prometheus text-format metrics endpoint."""
    info = get_system_info()

    with _status_lock:
        state = _status.get("state", "idle")
        stage = _status.get("stage")
        upload_recv = _status.get("bytes_received") or 0
        upload_total = _status.get("bytes_total") or 0
        current_file_bytes = _status.get("file_size_bytes") or 0

    stage_map = {"loading": 2, "transcribing": 3, "aligning": 4, "diarizing": 5}
    if state == "receiving":
        stage_num = 1
    elif state == "processing":
        stage_num = stage_map.get(stage or "", 2)
    else:
        stage_num = 0

    uptime = time.time() - _server_start_time

    with _metrics_lock:
        m = dict(_metrics)

    lines = [
        "# HELP whisper_server_info Server info",
        "# TYPE whisper_server_info gauge",
        f'whisper_server_info{{model="{info.get("model","unknown")}",device="{info.get("device","unknown")}",gpu="{info.get("gpu","none")}"}} 1',
        "",
        "# HELP whisper_server_uptime_seconds Server uptime",
        "# TYPE whisper_server_uptime_seconds gauge",
        f"whisper_server_uptime_seconds {uptime:.2f}",
        "",
        "# HELP whisper_transcriptions_total Completed transcriptions",
        "# TYPE whisper_transcriptions_total counter",
        f"whisper_transcriptions_total {m['transcriptions_total']}",
        "",
        "# HELP whisper_transcriptions_failed_total Failed transcriptions",
        "# TYPE whisper_transcriptions_failed_total counter",
        f"whisper_transcriptions_failed_total {m['transcriptions_failed']}",
        "",
        "# HELP whisper_audio_seconds_total Total audio seconds processed",
        "# TYPE whisper_audio_seconds_total counter",
        f"whisper_audio_seconds_total {m['audio_seconds_total']:.2f}",
        "",
        "# HELP whisper_processing_seconds_total Total processing seconds",
        "# TYPE whisper_processing_seconds_total counter",
        f"whisper_processing_seconds_total {m['processing_seconds_total']:.2f}",
        "",
        "# HELP whisper_currently_processing 1 if a transcription is in progress",
        "# TYPE whisper_currently_processing gauge",
        f"whisper_currently_processing {m['currently_processing']}",
        "",
        "# HELP whisper_current_stage Current stage (0=idle,1=receiving,2=loading,3=transcribing,4=aligning,5=diarizing)",
        "# TYPE whisper_current_stage gauge",
        f"whisper_current_stage {stage_num}",
        "",
        "# HELP whisper_upload_bytes_received Bytes received during upload",
        "# TYPE whisper_upload_bytes_received gauge",
        f"whisper_upload_bytes_received {upload_recv}",
        "",
        "# HELP whisper_upload_bytes_total Expected upload size",
        "# TYPE whisper_upload_bytes_total gauge",
        f"whisper_upload_bytes_total {upload_total}",
        "",
        "# HELP whisper_current_file_bytes Size of file being processed",
        "# TYPE whisper_current_file_bytes gauge",
        f"whisper_current_file_bytes {current_file_bytes}",
        "",
        "# HELP whisper_last_realtime_factor RTF of last transcription",
        "# TYPE whisper_last_realtime_factor gauge",
        f"whisper_last_realtime_factor {m['last_realtime_factor']:.2f}",
        "",
        "# HELP whisper_last_duration_seconds Duration of last file",
        "# TYPE whisper_last_duration_seconds gauge",
        f"whisper_last_duration_seconds {m['last_duration_seconds']:.2f}",
        "",
        "# HELP whisper_last_processing_seconds Processing time of last file",
        "# TYPE whisper_last_processing_seconds gauge",
        f"whisper_last_processing_seconds {m['last_processing_seconds']:.2f}",
        "",
    ]

    vram_total_bytes = info.get("vram_total_bytes")
    vram_used_bytes = info.get("vram_used_bytes")
    if vram_total_bytes and vram_used_bytes:
        lines += [
            "# HELP whisper_vram_total_bytes Total GPU VRAM",
            "# TYPE whisper_vram_total_bytes gauge",
            f"whisper_vram_total_bytes {vram_total_bytes}",
            "",
            "# HELP whisper_vram_used_bytes GPU VRAM in use",
            "# TYPE whisper_vram_used_bytes gauge",
            f"whisper_vram_used_bytes {vram_used_bytes}",
            "",
        ]

    return Response("\n".join(lines) + "\n", mimetype="text/plain")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info("Starting Whisper Transcription Server")
    logger.info("System info: %s", get_system_info())
    app.run(host="0.0.0.0", port=9000, threaded=True)
