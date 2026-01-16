"""
Transcription logic using WhisperX
Handles audio transcription with speaker diarization
"""

import gc
import logging
import typing
from typing import Optional
from datetime import datetime

import torch
import whisperx
from whisperx.diarize import DiarizationPipeline

logger = logging.getLogger(__name__)

# Model configuration - optimized for GTX 1650 (4GB VRAM)
MODEL_SIZE = "small"  # Options: tiny, base, small, medium
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
COMPUTE_TYPE = "float16" if DEVICE == "cuda" else "int8"
BATCH_SIZE = 4  # Reduced from 8 for GTX 1650 4GB - prevents OOM on long files

# Aggressive memory management - clear all models after each transcription
# Trade-off: ~30s reload time per file, but prevents VRAM fragmentation OOM
AGGRESSIVE_MEMORY_CLEANUP = True

# HuggingFace token for speaker diarization (pyannote)
# Get your token at: https://huggingface.co/settings/tokens
# Then accept terms at: https://huggingface.co/pyannote/speaker-diarization-3.1
HF_TOKEN = None  # Set this or use environment variable HF_TOKEN

# Global model cache
_model = None
_diarize_model = None


def get_hf_token():
    """Get HuggingFace token from env or config"""
    import os
    return HF_TOKEN or os.environ.get('HF_TOKEN')


def get_system_info() -> dict:
    """Get system information for health check"""
    import subprocess

    info = {
        "model": MODEL_SIZE,
        "device": DEVICE,
        "compute_type": COMPUTE_TYPE,
    }

    if torch.cuda.is_available():
        info["gpu"] = torch.cuda.get_device_name(0)
        # Use nvidia-smi for accurate VRAM readings (torch.cuda.memory_allocated only shows PyTorch tensors)
        try:
            result = subprocess.run(
                ['nvidia-smi', '--query-gpu=memory.total,memory.free', '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                total_mb, free_mb = map(int, result.stdout.strip().split(', '))
                info["vram_total"] = f"{total_mb / 1024:.1f}GB"
                info["vram_free"] = f"{free_mb / 1024:.1f}GB"
            else:
                # Fallback to PyTorch (less accurate)
                info["vram_total"] = f"{torch.cuda.get_device_properties(0).total_memory / 1024**3:.1f}GB"
                info["vram_free"] = f"{(torch.cuda.get_device_properties(0).total_memory - torch.cuda.memory_allocated()) / 1024**3:.1f}GB"
        except Exception:
            # Fallback to PyTorch
            info["vram_total"] = f"{torch.cuda.get_device_properties(0).total_memory / 1024**3:.1f}GB"
            info["vram_free"] = f"{(torch.cuda.get_device_properties(0).total_memory - torch.cuda.memory_allocated()) / 1024**3:.1f}GB"

    info["diarization_available"] = get_hf_token() is not None

    return info


def load_model():
    """Load WhisperX model (cached)"""
    global _model
    
    if _model is None:
        logger.info(f"Loading WhisperX model '{MODEL_SIZE}' on {DEVICE}...")
        _model = whisperx.load_model(
            MODEL_SIZE,
            device=DEVICE,
            compute_type=COMPUTE_TYPE
        )
        logger.info("Model loaded successfully")
    
    return _model


def load_diarize_model():
    """Load speaker diarization model (cached)"""
    global _diarize_model
    
    hf_token = get_hf_token()
    if not hf_token:
        logger.warning("No HuggingFace token set - diarization disabled")
        return None
    
    if _diarize_model is None:
        logger.info("Loading diarization model...")
        _diarize_model = DiarizationPipeline(
            use_auth_token=hf_token,
            device=DEVICE
        )
        logger.info("Diarization model loaded")
    
    return _diarize_model


def transcribe_audio(
    audio_path: str,
    diarize: bool = True,
    language: Optional[str] = None,
    status_callback: Optional[typing.Callable[[str], None]] = None
) -> dict:
    """
    Transcribe audio file with optional speaker diarization

    Args:
        audio_path: Path to audio/video file
        diarize: Enable speaker diarization
        language: Force language (None for auto-detect)
        status_callback: Called with stage name at each processing step

    Returns:
        dict with transcription results
    """

    def set_stage(stage: str):
        if status_callback:
            status_callback(stage)

    start_time = datetime.now()

    # Load audio
    set_stage("loading")
    logger.info(f"Loading audio: {audio_path}")
    audio = whisperx.load_audio(audio_path)
    duration = len(audio) / 16000  # whisperx loads at 16kHz
    logger.info(f"Audio duration: {duration:.1f}s ({duration/60:.1f} min)")
    
    # Load model and transcribe
    set_stage("transcribing")
    model = load_model()

    logger.info("Transcribing...")
    result = model.transcribe(
        audio,
        batch_size=BATCH_SIZE,
        language=language
    )
    
    detected_language = result.get("language", "unknown")
    logger.info(f"Detected language: {detected_language}")
    
    # Align whisper output
    set_stage("aligning")
    logger.info("Aligning timestamps...")
    model_a, metadata = whisperx.load_align_model(
        language_code=detected_language,
        device=DEVICE
    )
    result = whisperx.align(
        result["segments"],
        model_a,
        metadata,
        audio,
        DEVICE,
        return_char_alignments=False
    )
    
    # Free alignment model memory
    del model_a
    gc.collect()
    if DEVICE == "cuda":
        torch.cuda.empty_cache()
    
    # Speaker diarization
    speakers_found = []
    if diarize:
        set_stage("diarizing")
        diarize_model = load_diarize_model()

        if diarize_model:
            logger.info("Running speaker diarization...")
            try:
                diarize_segments = diarize_model(audio)
                result = whisperx.assign_word_speakers(diarize_segments, result)
                
                # Extract unique speakers
                speakers_found = list(set(
                    seg.get("speaker", "UNKNOWN")
                    for seg in result.get("segments", [])
                ))
                logger.info(f"Found {len(speakers_found)} speakers: {speakers_found}")
            except Exception as e:
                logger.error(f"Diarization failed: {e}")
        else:
            logger.warning("Diarization skipped - no HF token")
    
    # Build response
    processing_time = (datetime.now() - start_time).total_seconds()
    
    segments = []
    full_text_parts = []
    
    for seg in result.get("segments", []):
        segment_data = {
            "start": round(seg["start"], 3),
            "end": round(seg["end"], 3),
            "text": seg["text"].strip(),
        }
        
        if "speaker" in seg:
            segment_data["speaker"] = seg["speaker"]
        
        # Include word-level timestamps if available
        if "words" in seg:
            segment_data["words"] = [
                {
                    "word": w.get("word", ""),
                    "start": round(w.get("start", 0), 3),
                    "end": round(w.get("end", 0), 3),
                    "score": round(w.get("score", 0), 3)
                }
                for w in seg["words"]
                if "word" in w
            ]
        
        segments.append(segment_data)
        
        # Build full text with speaker labels
        speaker = seg.get("speaker", "")
        text = seg["text"].strip()
        if speaker:
            full_text_parts.append(f"[{speaker}] {text}")
        else:
            full_text_parts.append(text)
    
    response = {
        "success": True,
        "duration": round(duration, 2),
        "language": detected_language,
        "processing_time": round(processing_time, 2),
        "realtime_factor": round(duration / processing_time, 2) if processing_time > 0 else 0,
        "speakers": speakers_found,
        "segments": segments,
        "text": "\n".join(full_text_parts),
        "model": MODEL_SIZE,
        "device": DEVICE,
    }
    
    logger.info(f"Transcription complete in {processing_time:.1f}s (RTF: {response['realtime_factor']:.1f}x)")

    # Memory cleanup after each transcription
    if AGGRESSIVE_MEMORY_CLEANUP:
        # Clear ALL models to prevent VRAM fragmentation over many files
        clear_gpu_memory()
    else:
        # Original behavior: only clear diarization model
        global _diarize_model
        if _diarize_model is not None:
            del _diarize_model
            _diarize_model = None
            gc.collect()
            if DEVICE == "cuda":
                torch.cuda.empty_cache()
            logger.info("Diarization model unloaded to free VRAM")

    return response


def clear_gpu_memory():
    """Clear ALL GPU memory - unloads all models to prevent VRAM fragmentation"""
    global _model, _diarize_model

    vram_before = None
    if torch.cuda.is_available():
        vram_before = torch.cuda.memory_allocated() / 1024**3

    _model = None
    _diarize_model = None

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        vram_after = torch.cuda.memory_allocated() / 1024**3
        logger.info(f"GPU memory cleared: {vram_before:.2f}GB -> {vram_after:.2f}GB")
    else:
        logger.info("GPU memory cleared")


def is_oom_error(exception: Exception) -> bool:
    """Check if an exception is a CUDA out-of-memory error"""
    error_str = str(exception).lower()
    return any(x in error_str for x in ["out of memory", "cuda", "oom", "allocate"])
