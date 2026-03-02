"""
Transcription logic using WhisperX.

Handles audio transcription with optional speaker diarization.

Key design decisions:
- Single-GPU (GTX 1650, 4 GB VRAM): model loading is serialised by _model_lock.
- keep_warm mode: model stays loaded between requests if last use was < MODEL_TTL_SECONDS ago.
- STT mode: callers can pass align=False + diarize=False for low-latency voice-to-text;
  the request field ``mode`` controls this ("stt" skips alignment and diarization).
- OOM recovery: clear_gpu_memory() is always called on error paths, not just success.
"""

from __future__ import annotations

import gc
import logging
import os
import subprocess
import threading
import time
import typing
from datetime import datetime
from typing import Callable, Optional

import torch
import whisperx
from whisperx.diarize import DiarizationPipeline

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration (override via environment variables)
# ---------------------------------------------------------------------------

MODEL_SIZE: str = os.environ.get("WHISPER_MODEL", "small")
DEVICE: str = "cuda" if torch.cuda.is_available() else "cpu"
COMPUTE_TYPE: str = "float16" if DEVICE == "cuda" else "int8"
BATCH_SIZE: int = int(os.environ.get("WHISPER_BATCH_SIZE", "4"))

# How long to keep the model in VRAM after the last request (seconds).
# Set to 0 to restore the old aggressive-unload behaviour (good for overnight batch runs).
MODEL_TTL_SECONDS: int = int(os.environ.get("WHISPER_MODEL_TTL", "300"))

# Languages for which WhisperX ships an alignment model.
# Alignment is skipped automatically when detected_language is not in this set.
SUPPORTED_ALIGN_LANGUAGES: frozenset[str] = frozenset({
    "en", "fr", "de", "es", "it", "ja", "zh", "nl", "uk", "pt",
    "ar", "cs", "ru", "pl", "hu", "fi", "fa", "el", "tr", "da",
    "he", "vi", "ko", "ur", "te", "hi", "ca", "ml",
})

# HuggingFace token for speaker diarization (pyannote).
# Prefer the environment variable; the module-level constant is intentionally absent.
HF_TOKEN: Optional[str] = os.environ.get("HF_TOKEN")

# ---------------------------------------------------------------------------
# Nvidia-smi result cache (avoid forking a subprocess on every /health call)
# ---------------------------------------------------------------------------

_smi_cache: dict = {}
_smi_cache_lock = threading.Lock()
_smi_cache_ts: float = 0.0
_SMI_CACHE_TTL: float = 10.0  # seconds


def _fetch_vram_from_smi() -> dict:
    """Return VRAM stats from nvidia-smi, with a 10-second cache."""
    global _smi_cache, _smi_cache_ts
    now = time.monotonic()
    with _smi_cache_lock:
        if now - _smi_cache_ts < _SMI_CACHE_TTL and _smi_cache:
            return _smi_cache.copy()
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            total_mb, free_mb = map(int, result.stdout.strip().split(", "))
            data = {
                "vram_total_mb": total_mb,
                "vram_free_mb": free_mb,
                "vram_total": f"{total_mb / 1024:.1f}GB",
                "vram_free": f"{free_mb / 1024:.1f}GB",
                "vram_total_bytes": total_mb * 1024 * 1024,
                "vram_used_bytes": (total_mb - free_mb) * 1024 * 1024,
            }
        else:
            data = _pytorch_vram_fallback()
    except Exception:
        data = _pytorch_vram_fallback()

    with _smi_cache_lock:
        _smi_cache = data
        _smi_cache_ts = time.monotonic()
    return data


def _pytorch_vram_fallback() -> dict:
    props = torch.cuda.get_device_properties(0)
    total = props.total_memory
    free = total - torch.cuda.memory_allocated()
    return {
        "vram_total_mb": total // (1024 * 1024),
        "vram_free_mb": free // (1024 * 1024),
        "vram_total": f"{total / 1024 ** 3:.1f}GB",
        "vram_free": f"{free / 1024 ** 3:.1f}GB",
        "vram_total_bytes": total,
        "vram_used_bytes": total - free,
    }


def get_system_info() -> dict:
    """Return system information for the /health endpoint."""
    info: dict = {
        "model": MODEL_SIZE,
        "device": DEVICE,
        "compute_type": COMPUTE_TYPE,
    }
    if torch.cuda.is_available():
        info["gpu"] = torch.cuda.get_device_name(0)
        vram = _fetch_vram_from_smi()
        info.update({
            "vram_total": vram["vram_total"],
            "vram_free": vram["vram_free"],
            "vram_total_bytes": vram["vram_total_bytes"],
            "vram_used_bytes": vram["vram_used_bytes"],
        })
    info["diarization_available"] = HF_TOKEN is not None
    return info


# ---------------------------------------------------------------------------
# Model cache with TTL-based keep-warm and thread safety
# ---------------------------------------------------------------------------

_model_lock = threading.Lock()
_model: Optional[object] = None
_model_last_used: float = 0.0

_diarize_lock = threading.Lock()
_diarize_model: Optional[DiarizationPipeline] = None
_diarize_last_used: float = 0.0


def _load_model() -> object:
    """Load (or return cached) WhisperX transcription model. Thread-safe."""
    global _model, _model_last_used
    with _model_lock:
        if _model is None:
            logger.info("Loading WhisperX model '%s' on %s ...", MODEL_SIZE, DEVICE)
            _model = whisperx.load_model(MODEL_SIZE, device=DEVICE, compute_type=COMPUTE_TYPE)
            logger.info("WhisperX model loaded")
        _model_last_used = time.monotonic()
        return _model


def _load_diarize_model() -> Optional[DiarizationPipeline]:
    """Load (or return cached) pyannote diarization pipeline. Thread-safe."""
    global _diarize_model, _diarize_last_used
    if not HF_TOKEN:
        logger.warning("No HuggingFace token — diarization disabled")
        return None
    with _diarize_lock:
        if _diarize_model is None:
            logger.info("Loading diarization model ...")
            _diarize_model = DiarizationPipeline(use_auth_token=HF_TOKEN, device=DEVICE)
            logger.info("Diarization model loaded")
        _diarize_last_used = time.monotonic()
        return _diarize_model


def _maybe_unload_models() -> None:
    """Unload models that have exceeded the TTL. Called after every transcription."""
    global _model, _model_last_used, _diarize_model, _diarize_last_used

    if MODEL_TTL_SECONDS == 0:
        # Aggressive mode: always unload everything.
        clear_gpu_memory()
        return

    now = time.monotonic()
    unloaded_any = False

    with _model_lock:
        if _model is not None and (now - _model_last_used) >= MODEL_TTL_SECONDS:
            logger.info("WhisperX model TTL expired — unloading")
            _model = None
            unloaded_any = True

    with _diarize_lock:
        if _diarize_model is not None and (now - _diarize_last_used) >= MODEL_TTL_SECONDS:
            logger.info("Diarization model TTL expired — unloading")
            _diarize_model = None
            unloaded_any = True

    if unloaded_any:
        gc.collect()
        if DEVICE == "cuda":
            torch.cuda.empty_cache()
            torch.cuda.reset_peak_memory_stats()


def clear_gpu_memory() -> None:
    """Forcibly unload all models and free GPU memory."""
    global _model, _diarize_model, _model_last_used, _diarize_last_used

    vram_before: Optional[float] = None
    if torch.cuda.is_available():
        vram_before = torch.cuda.memory_allocated() / 1024 ** 3

    with _model_lock:
        _model = None
        _model_last_used = 0.0
    with _diarize_lock:
        _diarize_model = None
        _diarize_last_used = 0.0

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        vram_after = torch.cuda.memory_allocated() / 1024 ** 3
        logger.info("GPU memory cleared: %.2fGB -> %.2fGB", vram_before, vram_after)
    else:
        logger.info("GPU memory cleared (CPU mode)")


def is_oom_error(exc: Exception) -> bool:
    """Return True if *exc* is a CUDA out-of-memory error."""
    msg = str(exc).lower()
    return any(kw in msg for kw in ("out of memory", "cuda", "oom", "allocate"))


# ---------------------------------------------------------------------------
# Main transcription entry point
# ---------------------------------------------------------------------------


def transcribe_audio(
    audio_path: str,
    *,
    diarize: bool = True,
    language: Optional[str] = None,
    align: bool = True,
    status_callback: Optional[Callable[[str], None]] = None,
) -> dict:
    """
    Transcribe an audio/video file.

    Parameters
    ----------
    audio_path:
        Path to the audio or video file.
    diarize:
        Whether to run speaker diarization (requires HF_TOKEN).
    language:
        BCP-47 language code to force (e.g. ``"en"``).  ``None`` = auto-detect.
    align:
        Whether to run word-level timestamp alignment.
        Pass ``False`` for STT/voice-input mode where sub-second timestamps
        are not needed and alignment latency would be perceptible.
    status_callback:
        Optional callable invoked with the current stage name at each step.

    Returns
    -------
    dict
        Transcription result compatible with the existing API contract.
    """

    def set_stage(stage: str) -> None:
        logger.info("Stage: %s", stage)
        if status_callback:
            status_callback(stage)

    start_time = datetime.now()

    try:
        # --- Load audio ---------------------------------------------------
        set_stage("loading")
        logger.info("Loading audio: %s", audio_path)
        audio = whisperx.load_audio(audio_path)
        duration = len(audio) / 16_000  # WhisperX always resamples to 16 kHz
        if duration == 0:
            raise ValueError(f"Audio file appears empty or corrupt: {audio_path}")
        logger.info("Audio duration: %.1fs (%.1f min)", duration, duration / 60)

        # --- Transcribe ---------------------------------------------------
        set_stage("transcribing")
        model = _load_model()
        logger.info("Transcribing ...")
        result = model.transcribe(audio, batch_size=BATCH_SIZE, language=language)

        detected_language: str = result.get("language") or "en"
        logger.info("Detected language: %s", detected_language)

        # --- Alignment (optional) -----------------------------------------
        if align:
            if detected_language in SUPPORTED_ALIGN_LANGUAGES:
                set_stage("aligning")
                logger.info("Aligning timestamps (language=%s) ...", detected_language)
                model_a, metadata = whisperx.load_align_model(
                    language_code=detected_language, device=DEVICE
                )
                result = whisperx.align(
                    result["segments"],
                    model_a,
                    metadata,
                    audio,
                    DEVICE,
                    return_char_alignments=False,
                )
                del model_a
                gc.collect()
                if DEVICE == "cuda":
                    torch.cuda.empty_cache()
            else:
                logger.warning(
                    "No alignment model for language '%s' — skipping alignment",
                    detected_language,
                )

        # --- Diarization (optional) ---------------------------------------
        speakers_found: list[str] = []
        if diarize:
            set_stage("diarizing")
            diarize_model = _load_diarize_model()
            if diarize_model is not None:
                logger.info("Running speaker diarization ...")
                try:
                    diarize_segments = diarize_model(audio)
                    result = whisperx.assign_word_speakers(diarize_segments, result)
                    # Preserve insertion order (deterministic)
                    speakers_found = list(
                        dict.fromkeys(
                            seg.get("speaker", "UNKNOWN")
                            for seg in result.get("segments", [])
                        )
                    )
                    logger.info(
                        "Found %d speaker(s): %s", len(speakers_found), speakers_found
                    )
                except Exception as exc:
                    logger.error("Diarization failed (continuing without): %s", exc)
            else:
                logger.warning("Diarization skipped — no HF token")

        # --- Build response -----------------------------------------------
        processing_time = (datetime.now() - start_time).total_seconds()

        segments: list[dict] = []
        full_text_parts: list[str] = []

        for seg in result.get("segments", []):
            # Guard against invalid segment timing (WhisperX alignment bug)
            if seg.get("end", 0) <= seg.get("start", 0):
                logger.debug(
                    "Skipping invalid segment [%.3f -> %.3f]: %s",
                    seg.get("start"), seg.get("end"), seg.get("text", ""),
                )
                continue

            segment_data: dict = {
                "start": round(seg["start"], 3),
                "end": round(seg["end"], 3),
                "text": seg["text"].strip(),
            }
            if "speaker" in seg:
                segment_data["speaker"] = seg["speaker"]
            if "words" in seg:
                segment_data["words"] = [
                    {
                        "word": w.get("word", ""),
                        "start": round(w.get("start", 0), 3),
                        "end": round(w.get("end", 0), 3),
                        "score": round(w.get("score", 0), 3),
                    }
                    for w in seg["words"]
                    if "word" in w
                ]
            segments.append(segment_data)

            speaker = seg.get("speaker", "")
            text = seg["text"].strip()
            full_text_parts.append(f"[{speaker}] {text}" if speaker else text)

        response: dict = {
            "success": True,
            "duration": round(duration, 2),
            "language": detected_language,
            "processing_time": round(processing_time, 2),
            "realtime_factor": (
                round(duration / processing_time, 2) if processing_time > 0 else 0
            ),
            "speakers": speakers_found,
            "segments": segments,
            "text": "\n".join(full_text_parts),
            "model": MODEL_SIZE,
            "device": DEVICE,
            "aligned": align,
            "diarized": diarize and bool(speakers_found),
        }

        logger.info(
            "Transcription complete in %.1fs (RTF: %.1fx, segments: %d)",
            processing_time,
            response["realtime_factor"],
            len(segments),
        )
        return response

    except Exception as exc:
        if is_oom_error(exc):
            logger.error("CUDA OOM during transcription — clearing GPU memory")
        else:
            logger.error("Transcription error: %s", exc, exc_info=True)
        # Always clean up GPU memory on error to restore a usable state.
        clear_gpu_memory()
        raise

    finally:
        # TTL-based keep-warm: only unload if the model has been idle long enough.
        _maybe_unload_models()
