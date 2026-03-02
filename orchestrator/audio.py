"""
Audio extraction utilities for the transcription orchestrator.

Extracts audio from video/audio files in a format optimized for
Whisper transcription (16kHz mono).
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Audio formats that don't need extraction (already audio-only)
AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus"})

# Video formats that need audio extraction
VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".avi", ".mov"})


def get_audio_duration(file_path: Path) -> Optional[float]:
    """Get duration of audio/video file in seconds using ffprobe."""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            import json
            info = json.loads(result.stdout)
            return float(info["format"]["duration"])
    except Exception as exc:
        logger.warning("Failed to get duration for %s: %s", file_path.name, exc)
    return None


def extract_audio(
    input_path: Path,
    output_path: Optional[Path] = None,
    sample_rate: int = 16000,
    mono: bool = True,
    format: str = "flac",
) -> Path:
    """
    Extract audio from video/audio file, optimized for Whisper.

    Parameters
    ----------
    input_path:
        Path to the input video or audio file.
    output_path:
        Path for the output audio file. If None, creates a temp file.
    sample_rate:
        Target sample rate (default 16000 Hz, what Whisper uses).
    mono:
        Convert to mono (default True, recommended for speech).
    format:
        Output format: "flac" (lossless), "wav", or "mp3".

    Returns
    -------
    Path
        Path to the extracted audio file.

    Raises
    ------
    subprocess.CalledProcessError
        If ffmpeg fails.
    FileNotFoundError
        If input file doesn't exist.
    """
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    # Determine output path
    if output_path is None:
        suffix = f".{format}"
        output_path = Path(tempfile.mktemp(suffix=suffix))

    # Build ffmpeg command
    cmd = [
        "ffmpeg",
        "-y",                           # Overwrite output
        "-i", str(input_path),          # Input file
        "-vn",                           # No video
    ]

    # Audio channels
    if mono:
        cmd.extend(["-ac", "1"])

    # Sample rate
    cmd.extend(["-ar", str(sample_rate)])

    # Output codec based on format
    if format == "flac":
        cmd.extend(["-c:a", "flac"])
    elif format == "wav":
        cmd.extend(["-c:a", "pcm_s16le"])
    elif format == "mp3":
        cmd.extend(["-c:a", "libmp3lame", "-q:a", "2"])
    else:
        raise ValueError(f"Unsupported format: {format}")

    cmd.append(str(output_path))

    # Log and execute
    input_size = input_path.stat().st_size / (1024 * 1024)
    logger.info(
        "Extracting audio: %s (%.1f MB) -> %s",
        input_path.name, input_size, output_path.name,
    )

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=300,  # 5 minute timeout for extraction
    )

    if result.returncode != 0:
        logger.error("ffmpeg failed: %s", result.stderr)
        raise subprocess.CalledProcessError(
            result.returncode, cmd, result.stdout, result.stderr
        )

    output_size = output_path.stat().st_size / (1024 * 1024)
    logger.info(
        "Audio extracted: %s (%.1f MB) - %.1fx smaller",
        output_path.name, output_size, input_size / output_size if output_size > 0 else 0,
    )

    return output_path


def needs_extraction(file_path: Path) -> bool:
    """
    Check if file needs audio extraction.
    
    Returns True for video files, False for audio files.
    Audio files may still need resampling, but that's handled by the worker.
    """
    suffix = file_path.suffix.lower()
    return suffix in VIDEO_EXTENSIONS


def prepare_audio_for_transcription(
    file_path: Path,
    temp_dir: Optional[Path] = None,
) -> tuple[Path, bool]:
    """
    Prepare a file for transcription by extracting audio if needed.

    Parameters
    ----------
    file_path:
        Path to the input file (video or audio).
    temp_dir:
        Directory for temporary files. If None, uses system temp.

    Returns
    -------
    tuple[Path, bool]
        (path_to_audio, is_temp_file)
        If is_temp_file is True, the caller should delete it after use.
    """
    suffix = file_path.suffix.lower()

    # Already an audio file - check if it needs resampling
    if suffix in AUDIO_EXTENSIONS:
        # For now, send as-is. The worker can handle resampling.
        # In the future, we could check sample rate and resample here.
        logger.debug("File is already audio: %s", file_path.name)
        return file_path, False

    # Video file - extract audio
    if suffix in VIDEO_EXTENSIONS:
        if temp_dir:
            output_path = temp_dir / f"{file_path.stem}.flac"
        else:
            output_path = None  # Will create temp file

        extracted = extract_audio(file_path, output_path, format="flac")
        return extracted, True

    # Unknown format - try extraction anyway
    logger.warning("Unknown format %s, attempting extraction", suffix)
    extracted = extract_audio(file_path, format="flac")
    return extracted, True
