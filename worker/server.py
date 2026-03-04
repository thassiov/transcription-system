"""
Transcription Worker Coordinator (v3)

A thin coordination layer that orchestrates transcription and diarization
by calling external services (Speaches for STT, Pyannote for diarization).

This replaces the monolithic whisper-server with a microservices approach:
- Speaches: OpenAI-compatible transcription with streaming + built-in VAD
- Pyannote: Speaker diarization with progress updates

The worker receives audio files, coordinates the pipeline, merges results,
and provides real-time progress updates to the orchestrator.

VAD (Voice Activity Detection) is used for progress estimation during
transcription. Speaches provides this via /v1/audio/speech/timestamps.

Environment variables:
    SPEACHES_URL        Speaches server URL (default: http://speaches:8000)
    PYANNOTE_URL        Pyannote server URL (default: http://pyannote:5000)
    PORT                Server port (default: 9000)
"""

from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import requests
from flask import Flask, Response, jsonify, request
from flask_cors import CORS

# ---------------------------------------------------------------------------
# Logging — structured JSON for Loki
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

SPEACHES_URL = os.environ.get("SPEACHES_URL", "http://speaches:8000")
PYANNOTE_URL = os.environ.get("PYANNOTE_URL", "http://pyannote:5000")
PORT = int(os.environ.get("PORT", "9000"))

# Note: VAD is handled by Speaches' built-in /v1/audio/speech/timestamps endpoint
# No separate VAD service needed.

# VAD settings - must match between VAD endpoint and transcription endpoint
# These are passed to both calls to ensure segment counts match for progress tracking.
# See: patches/speaches-vad-params.sh for the patch that exposes these on transcription.
VAD_MAX_SPEECH_DURATION_S = 30.0  # Max segment length (matches Speaches default)
VAD_MIN_SILENCE_DURATION_MS = 160  # Min silence to split (matches Speaches default)

ALLOWED_EXTENSIONS = {
    ".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus",
    ".mp4", ".mkv", ".webm", ".avi", ".mov",
}

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(__name__)
CORS(app)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024 * 1024  # 5 GB

# ---------------------------------------------------------------------------
# Concurrency guard — one transcription at a time
# ---------------------------------------------------------------------------

_transcribe_semaphore = threading.Semaphore(1)

# ---------------------------------------------------------------------------
# Request state
# ---------------------------------------------------------------------------

_status_lock = threading.Lock()
_status: dict = {
    "state": "idle",         # idle | receiving | processing | error
    "stage": None,           # analyzing | transcribing | diarizing | merging
    "file": None,
    "file_size_bytes": None,
    "started_at": None,
    "error": None,
    "last_completed": None,
    "vad_info": None,        # VAD analysis result (segment_count, speech_seconds)
    "transcription_progress": None,  # segments_done, segments_remaining, percent
    "diarization_progress": None,
    "job_id": None,          # Current job ID (for cancellation)
}

# ---------------------------------------------------------------------------
# Cancellation support
# ---------------------------------------------------------------------------

_cancel_lock = threading.Lock()
_cancel_requested: set[str] = set()  # Set of job IDs that should be cancelled


class CancellationRequested(Exception):
    """Raised when a job is cancelled."""
    pass


def request_cancellation(job_id: str) -> bool:
    """Request cancellation of a job. Returns True if job was in progress."""
    with _status_lock:
        current_job = _status.get("job_id")
        if current_job == job_id and _status["state"] == "processing":
            with _cancel_lock:
                _cancel_requested.add(job_id)
            logger.info("Cancellation requested for job %s", job_id)
            return True
    return False


def check_cancellation(job_id: str) -> None:
    """Check if cancellation was requested. Raises CancellationRequested if so."""
    with _cancel_lock:
        if job_id in _cancel_requested:
            _cancel_requested.discard(job_id)
            raise CancellationRequested(f"Job {job_id} was cancelled")


def clear_cancellation(job_id: str) -> None:
    """Clear any pending cancellation request for a job."""
    with _cancel_lock:
        _cancel_requested.discard(job_id)

# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

_metrics_lock = threading.Lock()
_METRICS_FILE = Path(os.environ.get("METRICS_FILE", "/data/metrics.json"))
_server_start_time = time.time()


def _load_metrics() -> dict:
    default: dict = {
        "transcriptions_total": 0,
        "transcriptions_failed": 0,
        "audio_seconds_total": 0.0,
        "processing_seconds_total": 0.0,
        "currently_processing": 0,
    }
    try:
        saved = json.loads(_METRICS_FILE.read_text())
        for key in default:
            if key in saved:
                default[key] = saved[key]
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return default


def _save_metrics(snapshot: dict) -> None:
    try:
        _METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _METRICS_FILE.write_text(json.dumps(snapshot))
    except OSError as exc:
        logger.error("Failed to persist metrics: %s", exc)


_metrics = _load_metrics()

# ---------------------------------------------------------------------------
# Service health checks
# ---------------------------------------------------------------------------


def check_speaches() -> dict:
    """Check Speaches service health."""
    try:
        resp = requests.get(f"{SPEACHES_URL}/health", timeout=5)
        resp.raise_for_status()
        return {"status": "ok", **resp.json()}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def check_pyannote() -> dict:
    """Check Pyannote service health."""
    try:
        resp = requests.get(f"{PYANNOTE_URL}/health", timeout=5)
        resp.raise_for_status()
        return {"status": "ok", **resp.json()}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


# ---------------------------------------------------------------------------
# VAD (Voice Activity Detection) for progress estimation
# ---------------------------------------------------------------------------
# Note: VAD is provided by Speaches' built-in /v1/audio/speech/timestamps endpoint.
# No separate health check needed - if Speaches is healthy, VAD is available.


class TranscriptionProgressTracker:
    """
    Tracks transcription progress using VAD segments.
    
    VAD tells us how many segments exist and their end times.
    As Speaches streams deltas (one per segment), we match delta count
    to VAD segments to calculate exact progress.
    """
    
    def __init__(self):
        self.vad_segments: list = []  # [{start, end, duration}, ...]
        self.total_duration: float = 0.0
        self.segments_received: int = 0
        self.start_time = time.time()
        self._lock = threading.Lock()
        self._vad_ready = threading.Event()
    
    def set_vad_result(self, vad_result: Optional[dict]) -> None:
        """Called when VAD completes."""
        with self._lock:
            if vad_result:
                self.vad_segments = vad_result.get("segments", [])
                self.total_duration = vad_result.get("total_audio_seconds", 0)
                logger.info(
                    "VAD ready: %d segments, %.1fs total",
                    len(self.vad_segments), self.total_duration
                )
            else:
                logger.warning("VAD failed, progress tracking unavailable")
        self._vad_ready.set()
    
    def wait_for_vad(self, timeout: float = 300) -> bool:
        """Wait for VAD to complete. Returns True if VAD succeeded."""
        self._vad_ready.wait(timeout=timeout)
        with self._lock:
            return len(self.vad_segments) > 0
    
    def on_segment_received(self) -> dict:
        """
        Called when a delta/segment is received from Speaches.
        
        Returns progress info.
        """
        with self._lock:
            self.segments_received += 1
            
            if not self.vad_segments or not self.total_duration:
                return {
                    "percent": 0,
                    "segments_done": self.segments_received,
                    "segments_total": 0,
                    "transcribed_seconds": 0,
                    "total_seconds": 0,
                }
            
            # Match segment count to VAD segments
            segment_idx = min(self.segments_received, len(self.vad_segments)) - 1
            current_end = self.vad_segments[segment_idx]["end"]
            percent = min(100, int((current_end / self.total_duration) * 100))
            
            return {
                "percent": percent,
                "segments_done": self.segments_received,
                "segments_total": len(self.vad_segments),
                "transcribed_seconds": round(current_end, 1),
                "total_seconds": round(self.total_duration, 1),
            }


def get_vad_segments(audio_path: str) -> Optional[dict]:
    """
    Get speech segments from Speaches' built-in VAD endpoint.
    
    Calls: POST /v1/audio/speech/timestamps
    
    The endpoint returns segments in milliseconds.
    We convert to seconds for consistency.
    
    Returns:
        {
            "segments": [{"start": 0.0, "end": 5.58, "duration": 5.58}, ...],
            "total_speech_seconds": 20.85,
            "segment_count": 5,
        }
        
    Returns None if VAD fails (non-critical - progress tracking just won't work).
    """
    try:
        # Detect MIME type
        ext = Path(audio_path).suffix.lower()
        mime_types = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".flac": "audio/flac",
            ".m4a": "audio/mp4",
            ".ogg": "audio/ogg",
            ".webm": "audio/webm",
        }
        mime_type = mime_types.get(ext, "audio/wav")
        
        with open(audio_path, "rb") as f:
            # Use VAD settings that match what we'll pass to transcription endpoint.
            # This ensures VAD segment count matches streaming delta count.
            resp = requests.post(
                f"{SPEACHES_URL}/v1/audio/speech/timestamps",
                files={"file": (Path(audio_path).name, f, mime_type)},
                data={
                    "max_speech_duration_s": str(VAD_MAX_SPEECH_DURATION_S),
                    "min_silence_duration_ms": str(VAD_MIN_SILENCE_DURATION_MS),
                },
                timeout=300,  # 5 min timeout for long files
            )
        resp.raise_for_status()
        
        # Response is a list: [{"start": 736, "end": 5088}, ...]
        # Values are in milliseconds
        raw_segments = resp.json()
        
        # Debug: log raw response
        logger.info("VAD raw response: %s", raw_segments[:5] if len(raw_segments) > 5 else raw_segments)
        
        # Convert milliseconds to seconds
        segments = []
        total_speech_seconds = 0.0
        
        for seg in raw_segments:
            start_sec = seg["start"] / 1000.0
            end_sec = seg["end"] / 1000.0
            duration = end_sec - start_sec
            segments.append({
                "start": round(start_sec, 3),
                "end": round(end_sec, 3),
                "duration": round(duration, 3),
            })
            total_speech_seconds += duration
        
        result = {
            "segments": segments,
            "total_speech_seconds": round(total_speech_seconds, 2),
            "segment_count": len(segments),
        }
        
        logger.info(
            "VAD complete: %d segments, %.1fs of speech detected",
            len(segments),
            total_speech_seconds,
        )
        return result
        
    except Exception as exc:
        logger.warning("VAD failed, progress estimation disabled: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Transcription via Speaches (OpenAI-compatible API)
# ---------------------------------------------------------------------------


def transcribe_with_speaches(
    audio_path: str,
    language: Optional[str] = None,
    progress_callback: Optional[Callable[[dict], None]] = None,
) -> dict:
    """
    Transcribe audio using Speaches (OpenAI-compatible API).
    
    Returns:
        {
            "text": str,
            "words": [{"word": str, "start": float, "end": float}, ...],
            "language": str,
            "duration": float,
        }
    """
    logger.info("Calling Speaches for transcription: %s", audio_path)
    
    # Detect MIME type based on file extension
    ext = Path(audio_path).suffix.lower()
    mime_types = {
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".webm": "audio/webm",
    }
    mime_type = mime_types.get(ext, "audio/wav")
    
    with open(audio_path, "rb") as f:
        files = {"file": (Path(audio_path).name, f, mime_type)}
        data = {
            "model": "Systran/faster-whisper-small",  # Required by OpenAI-compatible API
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
        }
        if language:
            data["language"] = language
        
        # Note: Speaches streaming would use a different endpoint
        # For now, use synchronous call
        resp = requests.post(
            f"{SPEACHES_URL}/v1/audio/transcriptions",
            files=files,
            data=data,
            timeout=3600,  # 1 hour timeout for long files
        )
    
    resp.raise_for_status()
    result = resp.json()
    
    # Extract words with timestamps
    words = []
    if "words" in result:
        words = result["words"]
    elif "segments" in result:
        # Extract words from segments
        for seg in result.get("segments", []):
            for w in seg.get("words", []):
                words.append({
                    "word": w.get("word", ""),
                    "start": w.get("start", 0),
                    "end": w.get("end", 0),
                })
    
    return {
        "text": result.get("text", ""),
        "words": words,
        "language": result.get("language", "en"),
        "duration": result.get("duration", 0),
        "segments": result.get("segments", []),
    }


def transcribe_with_speaches_streaming(
    audio_path: str,
    language: Optional[str] = None,
    progress_callback: Optional[Callable[[dict], None]] = None,
    vad_segments: Optional[list] = None,
    total_duration: Optional[float] = None,
) -> dict:
    """
    Transcribe audio using Speaches streaming with VAD-based progress.
    
    This uses streaming to get progress updates as segments complete.
    Each streaming delta corresponds to a VAD segment, so we can calculate
    exact progress by matching delta count to VAD segment end times.
    
    Args:
        audio_path: Path to audio file
        language: Optional language code
        progress_callback: Called with progress updates
        vad_segments: Pre-computed VAD segments [{start, end, duration}, ...]
        total_duration: Total audio duration in seconds
    
    Returns same format as transcribe_with_speaches.
    """
    logger.info("Calling Speaches streaming: %s", audio_path)
    
    # Track progress using VAD segments
    segments_received = 0
    all_text = []
    
    # Detect MIME type
    ext = Path(audio_path).suffix.lower()
    mime_types = {
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".webm": "audio/webm",
    }
    mime_type = mime_types.get(ext, "audio/wav")
    
    # Use streaming transcription with matching VAD params
    with open(audio_path, "rb") as f:
        files = {"file": (Path(audio_path).name, f, mime_type)}
        data = {
            "model": "Systran/faster-whisper-small",
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
            "stream": "true",
            # Pass VAD params to match our VAD call (requires patched Speaches)
            "vad_max_speech_duration_s": str(VAD_MAX_SPEECH_DURATION_S),
            "vad_min_silence_duration_ms": str(VAD_MIN_SILENCE_DURATION_MS),
        }
        if language:
            data["language"] = language
        
        resp = requests.post(
            f"{SPEACHES_URL}/v1/audio/transcriptions",
            files=files,
            data=data,
            stream=True,
            timeout=3600,
        )
    
    resp.raise_for_status()
    
    # Process streamed segments
    for line in resp.iter_lines():
        if line:
            line_str = line.decode("utf-8")
            if line_str.startswith("data: "):
                try:
                    event_data = json.loads(line_str[6:])
                    event_type = event_data.get("type", "")
                    
                    # Handle progress events from patched Speaches
                    if event_type == "transcript.progress":
                        segment_idx = event_data.get("segment_index", 0)
                        total_segments = event_data.get("total_segments", 0)
                        segment_end = event_data.get("segment_end", 0)
                        
                        if total_segments > 0:
                            segments_remaining = total_segments - segment_idx
                            percent = min(100, int((segment_idx / total_segments) * 100))
                            
                            progress = {
                                "stage": "transcribing",
                                "percent": percent,
                                "segments_done": segment_idx,
                                "segments_total": total_segments,
                                "segments_remaining": segments_remaining,
                                "transcribed_seconds": round(segment_end, 1),
                                "total_seconds": round(total_duration, 1) if total_duration else 0,
                            }
                            
                            logger.info(
                                "Transcription progress: %d%% (%d/%d segments, %d remaining)",
                                percent, segment_idx, total_segments, segments_remaining,
                            )
                            
                            if progress_callback:
                                progress_callback(progress)
                    
                    elif event_type == "transcript.text.delta":
                        delta = event_data.get("delta", "")
                        all_text.append(delta)
                        segments_received += 1
                    
                    elif event_type == "transcript.text.done":
                        logger.info("Transcription streaming complete: %d segments", segments_received)
                        
                except json.JSONDecodeError:
                    logger.warning("Failed to parse streaming response: %s", line_str)
    
    # Streaming only gives text deltas - we need word timestamps for diarization.
    # Must call sync endpoint to get full structured result with timestamps.
    logger.info("Fetching full transcription result with timestamps...")
    result = transcribe_with_speaches(audio_path, language)
    
    return result


# ---------------------------------------------------------------------------
# Diarization via Pyannote
# ---------------------------------------------------------------------------


def diarize_with_pyannote(
    audio_path: str,
    progress_callback: Optional[Callable[[dict], None]] = None,
) -> list[dict]:
    """
    Run speaker diarization using Pyannote server.
    
    If progress_callback is provided, uses streaming endpoint for progress updates.
    
    Returns:
        [{"start": float, "end": float, "speaker": str}, ...]
    """
    logger.info("Calling Pyannote for diarization: %s", audio_path)
    
    if progress_callback:
        # Use streaming endpoint
        with open(audio_path, "rb") as f:
            resp = requests.post(
                f"{PYANNOTE_URL}/diarize/stream",
                files={"file": (Path(audio_path).name, f, "audio/flac")},
                stream=True,
                timeout=3600,
            )
        
        resp.raise_for_status()
        
        segments = []
        for line in resp.iter_lines():
            if line:
                line = line.decode("utf-8")
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    if data.get("done"):
                        if data.get("error"):
                            raise RuntimeError(data["error"])
                        segments = data.get("segments", [])
                        break
                    elif not data.get("keepalive"):
                        # Progress update
                        progress_callback(data)
        
        return segments
    
    else:
        # Use synchronous endpoint
        with open(audio_path, "rb") as f:
            resp = requests.post(
                f"{PYANNOTE_URL}/diarize",
                files={"file": (Path(audio_path).name, f, "audio/flac")},
                timeout=3600,
            )
        
        resp.raise_for_status()
        result = resp.json()
        
        if not result.get("success"):
            raise RuntimeError(result.get("error", "Diarization failed"))
        
        return result.get("segments", [])


# ---------------------------------------------------------------------------
# Result merging
# ---------------------------------------------------------------------------


def merge_transcript_with_speakers(
    transcript: dict,
    speaker_segments: list[dict],
) -> dict:
    """
    Merge transcription words with speaker diarization.
    
    For each word, find which speaker segment contains it and assign the speaker.
    Then group consecutive words by speaker into segments.
    """
    words = transcript.get("words", [])
    
    if not words or not speaker_segments:
        # No words or no speakers - return transcript as-is
        return transcript
    
    # Assign speaker to each word
    for word in words:
        word_mid = (word.get("start", 0) + word.get("end", 0)) / 2
        
        speaker = "UNKNOWN"
        for seg in speaker_segments:
            if seg["start"] <= word_mid <= seg["end"]:
                speaker = seg["speaker"]
                break
        
        word["speaker"] = speaker
    
    # Group words into segments by speaker
    segments = []
    current_segment = None
    
    for word in words:
        speaker = word.get("speaker", "UNKNOWN")
        
        if current_segment is None or current_segment["speaker"] != speaker:
            # Start new segment
            if current_segment:
                segments.append(current_segment)
            
            current_segment = {
                "start": word.get("start", 0),
                "end": word.get("end", 0),
                "speaker": speaker,
                "text": word.get("word", ""),
                "words": [word],
            }
        else:
            # Continue current segment
            current_segment["end"] = word.get("end", 0)
            current_segment["text"] += " " + word.get("word", "")
            current_segment["words"].append(word)
    
    if current_segment:
        segments.append(current_segment)
    
    # Clean up text
    for seg in segments:
        seg["text"] = seg["text"].strip()
    
    # Build full text with speaker labels
    full_text_parts = []
    for seg in segments:
        speaker = seg.get("speaker", "")
        text = seg["text"]
        full_text_parts.append(f"[{speaker}] {text}" if speaker else text)
    
    # Extract unique speakers
    speakers = list(dict.fromkeys(seg["speaker"] for seg in segments))
    
    return {
        "text": "\n".join(full_text_parts),
        "segments": segments,
        "speakers": speakers,
        "language": transcript.get("language", "en"),
        "duration": transcript.get("duration", 0),
        "words": words,
    }


# ---------------------------------------------------------------------------
# Main transcription pipeline
# ---------------------------------------------------------------------------


def process_audio(
    audio_path: str,
    diarize: bool = True,
    language: Optional[str] = None,
    status_callback: Optional[Callable[[str, Optional[dict]], None]] = None,
    job_id: Optional[str] = None,
) -> dict:
    """
    Process audio file through the transcription pipeline.
    
    1. Transcribe with Speaches
    2. Diarize with Pyannote (if enabled)
    3. Merge results
    
    Args:
        job_id: If provided, enables cancellation checking between stages.
    
    Raises:
        CancellationRequested: If the job was cancelled.
    """
    start_time = time.time()
    
    def set_stage(stage: str, progress: Optional[dict] = None) -> None:
        logger.info("Stage: %s", stage)
        if status_callback:
            status_callback(stage, progress)
    
    def check_cancel() -> None:
        if job_id:
            check_cancellation(job_id)
    
    # Check before starting
    check_cancel()
    
    # Step 0: Get VAD segments for progress tracking
    set_stage("analyzing")
    vad_result = get_vad_segments(audio_path)
    
    if vad_result:
        segment_count = vad_result.get("segment_count", 0)
        speech_seconds = vad_result.get("total_speech_seconds", 0)
        logger.info(
            "VAD analysis: %d speech segments, %.1fs of speech",
            segment_count,
            speech_seconds,
        )
        # Update status with VAD info for /status endpoint
        set_stage("analyzing", {
            "vad_complete": True,
            "segment_count": segment_count,
            "speech_seconds": speech_seconds,
        })
    else:
        logger.warning("VAD unavailable, progress tracking disabled")
        set_stage("analyzing", {"vad_complete": False})
    
    check_cancel()
    
    # Step 1: Transcription (streaming with VAD-based progress)
    set_stage("transcribing")
    
    def on_transcription_progress(progress: dict) -> None:
        set_stage("transcribing", progress)
    
    # Pass VAD segments to streaming transcription for progress tracking
    vad_segments = vad_result.get("segments", []) if vad_result else []
    total_duration = vad_result.get("total_speech_seconds", 0) if vad_result else 0
    
    transcript = transcribe_with_speaches_streaming(
        audio_path,
        language=language,
        progress_callback=on_transcription_progress,
        vad_segments=vad_segments,
        total_duration=total_duration,
    )
    
    logger.info(
        "Transcription complete: %d words, %.1fs duration",
        len(transcript.get("words", [])),
        transcript.get("duration", 0),
    )
    
    # Check for cancellation between stages
    check_cancel()
    
    # Step 2: Diarization (if enabled)
    speaker_segments = []
    if diarize:
        set_stage("diarizing")
        
        def on_diarization_progress(progress: dict) -> None:
            set_stage("diarizing", progress)
        
        speaker_segments = diarize_with_pyannote(
            audio_path,
            progress_callback=on_diarization_progress,
        )
        
        logger.info(
            "Diarization complete: %d segments",
            len(speaker_segments),
        )
    
    # Check for cancellation before merging
    check_cancel()
    
    # Step 3: Merge results
    set_stage("merging")
    
    if diarize and speaker_segments:
        result = merge_transcript_with_speakers(transcript, speaker_segments)
    else:
        # No diarization - use transcript segments directly
        result = {
            "text": transcript.get("text", ""),
            "segments": transcript.get("segments", []),
            "speakers": [],
            "language": transcript.get("language", "en"),
            "duration": transcript.get("duration", 0),
        }
    
    processing_time = time.time() - start_time
    
    result["success"] = True
    result["processing_time"] = round(processing_time, 2)
    result["realtime_factor"] = round(
        result.get("duration", 0) / processing_time if processing_time > 0 else 0,
        2,
    )
    result["diarized"] = diarize and len(result.get("speakers", [])) > 0
    
    return result


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _allowed(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


@app.route("/health", methods=["GET"])
def health_check() -> Response:
    """Health check - also checks downstream services."""
    with _status_lock:
        state = _status["state"]
        stage = _status["stage"]
    
    body = {
        "status": "ok",
        "state": state,
        "services": {
            "speaches": check_speaches(),
            "pyannote": check_pyannote(),
        },
    }
    
    if state == "processing" and stage:
        body["stage"] = stage
    
    # Overall status is error if any service is down
    if any(s.get("status") != "ok" for s in body["services"].values()):
        body["status"] = "degraded"
    
    return jsonify(body)


@app.route("/status", methods=["GET"])
def status() -> Response:
    """Detailed current state."""
    with _status_lock:
        return jsonify(dict(_status))


@app.route("/cancel/<job_id>", methods=["POST"])
def cancel_job(job_id: str) -> Response:
    """
    Cancel a running transcription job.
    
    The job will be cancelled at the next stage boundary (between transcription,
    diarization, and merging). In-progress model inference cannot be interrupted.
    
    Returns:
        200: Cancellation requested (job was in progress)
        404: Job not found or not in progress
    """
    if request_cancellation(job_id):
        return jsonify({
            "success": True,
            "message": f"Cancellation requested for job {job_id}",
        })
    else:
        return jsonify({
            "success": False,
            "error": f"Job {job_id} is not currently processing",
        }), 404


@app.route("/transcribe", methods=["POST"])
def transcribe() -> Response:
    """
    Transcribe an audio file.
    
    Form fields:
        file        : multipart file (required)
        diarize     : "true" | "false" (default "true")
        language    : BCP-47 code or "auto" (default auto)
        job_id      : Optional job ID for cancellation support
    """
    # Validation
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No file selected"}), 400
    if not _allowed(file.filename):
        return jsonify({
            "error": f"File type not allowed. Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        }), 400
    
    # Concurrency guard
    acquired = _transcribe_semaphore.acquire(blocking=False)
    if not acquired:
        with _status_lock:
            current_state = _status["state"]
            current_file = _status["file"]
            current_job = _status["job_id"]
        return jsonify({
            "error": "Server busy - one transcription at a time",
            "state": current_state,
            "current_file": current_file,
            "current_job_id": current_job,
        }), 503
    
    # Parse options
    diarize = request.form.get("diarize", "true").lower() == "true"
    language = request.form.get("language") or None
    job_id = request.form.get("job_id") or None
    if language == "auto":
        language = None
    
    filename = file.filename
    content_length = request.content_length or 0
    
    logger.info(
        "Transcription request: file=%s diarize=%s language=%s size=%d job_id=%s",
        filename, diarize, language, content_length, job_id,
    )
    
    temp_dir = tempfile.mkdtemp()
    
    try:
        # Update status: receiving
        with _status_lock:
            _status.update({
                "state": "receiving",
                "file": filename,
                "started_at": datetime.now().isoformat(),
                "error": None,
                "stage": None,
                "job_id": job_id,
            })
        
        temp_path = Path(temp_dir) / filename
        file.save(temp_path)
        file_size = temp_path.stat().st_size
        logger.info("Saved to temp: %s (%.1f MB)", temp_path, file_size / 1_048_576)
        
        # Update status: processing
        with _status_lock:
            _status["state"] = "processing"
            _status["file_size_bytes"] = file_size
        
        with _metrics_lock:
            _metrics["currently_processing"] = 1
        
        def on_stage(stage: str, progress: Optional[dict] = None) -> None:
            with _status_lock:
                _status["stage"] = stage
                if progress:
                    if stage == "analyzing":
                        _status["vad_info"] = progress
                    elif stage == "transcribing":
                        _status["transcription_progress"] = progress
                    elif stage == "diarizing":
                        _status["diarization_progress"] = progress
        
        # Process
        result = process_audio(
            str(temp_path),
            diarize=diarize,
            language=language,
            status_callback=on_stage,
            job_id=job_id,
        )
        
        logger.info(
            "Transcription complete: segments=%d duration=%.1fs rtf=%.2f",
            len(result.get("segments", [])),
            result.get("duration", 0),
            result.get("realtime_factor", 0),
        )
        
        # Update metrics
        with _metrics_lock:
            _metrics["currently_processing"] = 0
            _metrics["transcriptions_total"] += 1
            _metrics["audio_seconds_total"] += result.get("duration", 0)
            _metrics["processing_seconds_total"] += result.get("processing_time", 0)
            snapshot = dict(_metrics)
        _save_metrics(snapshot)
        
        with _status_lock:
            _status.update({
                "state": "idle",
                "stage": None,
                "file": None,
                "file_size_bytes": None,
                "vad_info": None,
                "transcription_progress": None,
                "diarization_progress": None,
                "job_id": None,
                "last_completed": {
                    "file": filename,
                    "job_id": job_id,
                    "finished_at": datetime.now().isoformat(),
                    "audio_duration_seconds": result.get("duration", 0),
                    "processing_time_seconds": result.get("processing_time", 0),
                },
            })
        
        return jsonify(result)
    
    except CancellationRequested as exc:
        logger.info("Job cancelled: %s", job_id)
        
        with _metrics_lock:
            _metrics["currently_processing"] = 0
            # Don't count cancellation as failure
            snapshot = dict(_metrics)
        _save_metrics(snapshot)
        
        with _status_lock:
            _status.update({
                "state": "idle",
                "stage": None,
                "error": None,
                "vad_info": None,
                "transcription_progress": None,
                "diarization_progress": None,
                "job_id": None,
            })
        
        # Clear any lingering cancellation request
        if job_id:
            clear_cancellation(job_id)
        
        return jsonify({
            "success": False,
            "cancelled": True,
            "error": "Job was cancelled",
            "job_id": job_id,
        }), 499  # Client Closed Request (informal but widely used)
    
    except Exception as exc:
        logger.error("Transcription failed for '%s': %s", filename, exc, exc_info=True)
        
        with _metrics_lock:
            _metrics["currently_processing"] = 0
            _metrics["transcriptions_failed"] += 1
            snapshot = dict(_metrics)
        _save_metrics(snapshot)
        
        with _status_lock:
            _status.update({
                "state": "error",
                "stage": None,
                "error": str(exc),
                "vad_info": None,
                "transcription_progress": None,
                "diarization_progress": None,
                "job_id": None,
            })
        
        # Clear any lingering cancellation request
        if job_id:
            clear_cancellation(job_id)
        
        return jsonify({"error": str(exc), "success": False}), 500
    
    finally:
        _transcribe_semaphore.release()
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.route("/metrics", methods=["GET"])
def prometheus_metrics() -> Response:
    """Prometheus metrics endpoint."""
    with _status_lock:
        state = _status.get("state", "idle")
        stage = _status.get("stage")
    
    stage_map = {"transcribing": 1, "diarizing": 2, "merging": 3}
    stage_num = stage_map.get(stage or "", 0) if state == "processing" else 0
    
    uptime = time.time() - _server_start_time
    
    with _metrics_lock:
        m = dict(_metrics)
    
    lines = [
        "# HELP worker_uptime_seconds Server uptime",
        "# TYPE worker_uptime_seconds gauge",
        f"worker_uptime_seconds {uptime:.2f}",
        "",
        "# HELP worker_transcriptions_total Completed transcriptions",
        "# TYPE worker_transcriptions_total counter",
        f"worker_transcriptions_total {m['transcriptions_total']}",
        "",
        "# HELP worker_transcriptions_failed_total Failed transcriptions",
        "# TYPE worker_transcriptions_failed_total counter",
        f"worker_transcriptions_failed_total {m['transcriptions_failed']}",
        "",
        "# HELP worker_audio_seconds_total Total audio seconds processed",
        "# TYPE worker_audio_seconds_total counter",
        f"worker_audio_seconds_total {m['audio_seconds_total']:.2f}",
        "",
        "# HELP worker_currently_processing 1 if processing",
        "# TYPE worker_currently_processing gauge",
        f"worker_currently_processing {m['currently_processing']}",
        "",
        "# HELP worker_current_stage Current stage (0=idle,1=transcribing,2=diarizing,3=merging)",
        "# TYPE worker_current_stage gauge",
        f"worker_current_stage {stage_num}",
        "",
    ]
    
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info("Starting Transcription Worker Coordinator")
    logger.info("Speaches URL: %s", SPEACHES_URL)
    logger.info("Pyannote URL: %s", PYANNOTE_URL)
    logger.info("Port: %d", PORT)
    
    # Check services on startup
    logger.info("Checking downstream services...")
    speaches_status = check_speaches()
    pyannote_status = check_pyannote()
    logger.info("Speaches: %s", speaches_status.get("status"))
    logger.info("Pyannote: %s", pyannote_status.get("status"))
    
    app.run(host="0.0.0.0", port=PORT, threaded=True)
