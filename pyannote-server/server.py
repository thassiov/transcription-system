"""
Pyannote Speaker Diarization Server

A minimal HTTP server that wraps pyannote.audio for speaker diarization.
Provides both synchronous and streaming (SSE) endpoints with progress updates.

Environment variables:
    HF_TOKEN            HuggingFace token for pyannote models (required)
    DIARIZATION_MODEL   Model name (default: pyannote/speaker-diarization-3.1)
    DEVICE              cuda or cpu (default: cuda if available)
    PORT                Server port (default: 5000)
"""

from __future__ import annotations

import gc
import json
import logging
import os
import queue
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import torch
from flask import Flask, Response, jsonify, request
from flask_cors import CORS

# ---------------------------------------------------------------------------
# Logging — structured JSON
# ---------------------------------------------------------------------------


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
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
# Configuration
# ---------------------------------------------------------------------------

HF_TOKEN = os.environ.get("HF_TOKEN")
DIARIZATION_MODEL = os.environ.get("DIARIZATION_MODEL", "pyannote/speaker-diarization-3.1")
DEVICE = os.environ.get("DEVICE", "cuda" if torch.cuda.is_available() else "cpu")
PORT = int(os.environ.get("PORT", "5000"))

if not HF_TOKEN:
    logger.error("HF_TOKEN environment variable is required")
    raise RuntimeError("HF_TOKEN not set - get one at https://huggingface.co/settings/tokens")

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(__name__)
CORS(app)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024  # 2 GB

# ---------------------------------------------------------------------------
# Model management
# ---------------------------------------------------------------------------

_pipeline = None
_pipeline_lock = threading.Lock()


def get_pipeline():
    """Load or return cached diarization pipeline."""
    global _pipeline
    with _pipeline_lock:
        if _pipeline is None:
            logger.info("Loading diarization model: %s on %s", DIARIZATION_MODEL, DEVICE)
            from pyannote.audio import Pipeline
            
            _pipeline = Pipeline.from_pretrained(
                DIARIZATION_MODEL,
                token=HF_TOKEN,
            )
            _pipeline.to(torch.device(DEVICE))
            logger.info("Diarization model loaded")
        return _pipeline


def clear_gpu_memory() -> None:
    """Clear GPU memory."""
    global _pipeline
    with _pipeline_lock:
        _pipeline = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        logger.info("GPU memory cleared")


# ---------------------------------------------------------------------------
# Progress hook for streaming
# ---------------------------------------------------------------------------


class StreamingProgressHook:
    """
    Hook that captures pyannote pipeline progress and pushes to a queue.
    
    Pyannote's hook is called with:
        - step_name: e.g., "segmentation", "embeddings", "clustering"
        - step_artifact: the output of that step
        - file: the input file dict
        - total: total items to process
        - completed: items completed so far
    """

    def __init__(self, progress_queue: queue.Queue):
        self.queue = progress_queue
        self.current_step = None
        self.start_time = time.monotonic()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def __call__(
        self,
        step_name: str,
        step_artifact: Any,
        file: Optional[dict] = None,
        total: Optional[int] = None,
        completed: Optional[int] = None,
    ):
        if completed is None:
            return

        # Calculate progress - ensure all values are Python native types for JSON serialization
        percent = int(round((completed / total) * 100)) if total and total > 0 else 0
        elapsed = time.monotonic() - self.start_time

        # Only send updates when step changes or at regular intervals
        update = {
            "stage": str(step_name),
            "progress": int(completed),
            "total": int(total) if total else 0,
            "percent": percent,
            "elapsed_seconds": round(float(elapsed), 1),
        }

        try:
            self.queue.put_nowait(update)
        except queue.Full:
            pass  # Drop update if queue is full


# ---------------------------------------------------------------------------
# Diarization logic
# ---------------------------------------------------------------------------


def run_diarization(audio_path: str, progress_queue: Optional[queue.Queue] = None) -> list[dict]:
    """
    Run speaker diarization on an audio file.
    
    Returns list of segments: [{"start": float, "end": float, "speaker": str}, ...]
    """
    pipeline = get_pipeline()
    
    if progress_queue:
        hook = StreamingProgressHook(progress_queue)
        with hook:
            result = pipeline(audio_path, hook=hook)
    else:
        result = pipeline(audio_path)
    
    # pyannote.audio 4.x returns DiarizeOutput with .speaker_diarization attribute
    # pyannote.audio 3.x returns Annotation directly
    if hasattr(result, 'speaker_diarization'):
        diarization = result.speaker_diarization
    else:
        diarization = result
    
    # Convert pyannote Annotation to list of segments
    segments = []
    for turn, _, speaker in diarization.itertracks(yield_label=True):
        segments.append({
            "start": round(float(turn.start), 3),
            "end": round(float(turn.end), 3),
            "speaker": str(speaker),
        })
    
    return segments


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    info = {
        "status": "ok",
        "model": DIARIZATION_MODEL,
        "device": DEVICE,
    }
    if torch.cuda.is_available():
        info["gpu"] = torch.cuda.get_device_name(0)
        info["vram_total"] = f"{torch.cuda.get_device_properties(0).total_memory / 1e9:.1f}GB"
    
    # Check if model is loaded
    with _pipeline_lock:
        info["model_loaded"] = _pipeline is not None
    
    return jsonify(info)


@app.route("/diarize", methods=["POST"])
def diarize():
    """
    Synchronous diarization endpoint.
    
    Accepts:
        - JSON body with {"audio_path": "/path/to/file"}
        - Or multipart file upload
    
    Returns:
        {"segments": [...], "speakers": [...], "processing_time": float}
    """
    start_time = time.monotonic()
    temp_file = None
    
    try:
        # Handle file upload or path
        if request.is_json:
            data = request.get_json()
            audio_path = data.get("audio_path")
            if not audio_path:
                return jsonify({"error": "audio_path required"}), 400
            if not Path(audio_path).exists():
                return jsonify({"error": f"File not found: {audio_path}"}), 400
        elif "file" in request.files:
            file = request.files["file"]
            temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".audio")
            file.save(temp_file.name)
            audio_path = temp_file.name
        else:
            return jsonify({"error": "No audio_path or file provided"}), 400
        
        logger.info("Diarizing: %s", audio_path)
        segments = run_diarization(audio_path)
        
        # Extract unique speakers
        speakers = list(dict.fromkeys(seg["speaker"] for seg in segments))
        
        processing_time = time.monotonic() - start_time
        logger.info(
            "Diarization complete: %d segments, %d speakers in %.1fs",
            len(segments), len(speakers), processing_time,
        )
        
        return jsonify({
            "success": True,
            "segments": segments,
            "speakers": speakers,
            "processing_time": round(processing_time, 2),
        })
    
    except Exception as exc:
        logger.error("Diarization failed: %s", exc, exc_info=True)
        return jsonify({"error": str(exc)}), 500
    
    finally:
        if temp_file:
            try:
                Path(temp_file.name).unlink()
            except OSError:
                pass


@app.route("/diarize/stream", methods=["POST"])
def diarize_stream():
    """
    Streaming diarization endpoint with SSE progress updates.
    
    Accepts:
        - JSON body with {"audio_path": "/path/to/file"}
        - Or multipart file upload
    
    Returns:
        Server-Sent Events stream:
        - Progress updates: {"stage": "...", "percent": int, ...}
        - Final result: {"done": true, "segments": [...], ...}
    """
    temp_file = None
    
    try:
        # Handle file upload or path
        if request.content_type and "application/json" in request.content_type:
            data = request.get_json()
            audio_path = data.get("audio_path")
            if not audio_path:
                return jsonify({"error": "audio_path required"}), 400
            if not Path(audio_path).exists():
                return jsonify({"error": f"File not found: {audio_path}"}), 400
        elif request.files and "file" in request.files:
            file = request.files["file"]
            temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".audio")
            file.save(temp_file.name)
            audio_path = temp_file.name
        else:
            return jsonify({"error": "No audio_path or file provided"}), 400
        
        # Create progress queue
        progress_queue: queue.Queue = queue.Queue(maxsize=100)
        result_holder: dict = {}
        error_holder: dict = {}
        temp_to_cleanup = temp_file.name if temp_file else None
        
        def run_in_background():
            try:
                start_time = time.monotonic()
                segments = run_diarization(audio_path, progress_queue)
                speakers = list(dict.fromkeys(seg["speaker"] for seg in segments))
                processing_time = time.monotonic() - start_time
                
                result_holder["segments"] = segments
                result_holder["speakers"] = speakers
                result_holder["processing_time"] = round(processing_time, 2)
                
                logger.info(
                    "Diarization complete: %d segments, %d speakers in %.1fs",
                    len(segments), len(speakers), processing_time,
                )
            except Exception as exc:
                logger.error("Diarization failed: %s", exc, exc_info=True)
                error_holder["error"] = str(exc)
            finally:
                progress_queue.put(None)  # Signal completion
                # Clean up temp file
                if temp_to_cleanup:
                    try:
                        Path(temp_to_cleanup).unlink()
                    except OSError:
                        pass
        
        # Start background thread
        thread = threading.Thread(target=run_in_background, daemon=True)
        thread.start()
        
        def generate():
            while True:
                try:
                    update = progress_queue.get(timeout=30)
                except queue.Empty:
                    # Send keepalive
                    yield f"data: {json.dumps({'keepalive': True})}\n\n"
                    continue
                
                if update is None:
                    # Done - send final result or error
                    if error_holder:
                        yield f"data: {json.dumps({'done': True, 'error': error_holder['error']})}\n\n"
                    else:
                        yield f"data: {json.dumps({'done': True, 'success': True, **result_holder})}\n\n"
                    break
                else:
                    yield f"data: {json.dumps(update)}\n\n"
        
        return Response(
            generate(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )
    
    except Exception as exc:
        logger.error("Stream setup failed: %s", exc, exc_info=True)
        if temp_file:
            try:
                Path(temp_file.name).unlink()
            except OSError:
                pass
        return jsonify({"error": str(exc)}), 500


@app.route("/metrics", methods=["GET"])
def metrics():
    """Prometheus metrics endpoint."""
    lines = [
        "# HELP pyannote_model_loaded Whether the model is loaded",
        "# TYPE pyannote_model_loaded gauge",
    ]
    
    with _pipeline_lock:
        loaded = 1 if _pipeline is not None else 0
    lines.append(f"pyannote_model_loaded {loaded}")
    
    if torch.cuda.is_available():
        props = torch.cuda.get_device_properties(0)
        used = torch.cuda.memory_allocated()
        lines.extend([
            "",
            "# HELP pyannote_vram_total_bytes Total GPU VRAM",
            "# TYPE pyannote_vram_total_bytes gauge",
            f"pyannote_vram_total_bytes {props.total_memory}",
            "",
            "# HELP pyannote_vram_used_bytes Used GPU VRAM",
            "# TYPE pyannote_vram_used_bytes gauge",
            f"pyannote_vram_used_bytes {used}",
        ])
    
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info("Starting Pyannote Diarization Server")
    logger.info("Model: %s, Device: %s, Port: %d", DIARIZATION_MODEL, DEVICE, PORT)
    
    # Pre-load model
    logger.info("Pre-loading model...")
    get_pipeline()
    
    app.run(host="0.0.0.0", port=PORT, threaded=True)
