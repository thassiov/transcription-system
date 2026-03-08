"""Shared audio processing utilities.

This module provides common audio format detection and conversion utilities
used by both the broker and client to avoid double-processing audio files.
"""

import asyncio
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

# Target audio format for transcription (Whisper optimal)
TARGET_FORMAT = "wav"
TARGET_CODEC = "pcm_s16le"
TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1


@dataclass
class AudioMetadata:
    """Audio file metadata from ffprobe."""

    duration_seconds: float
    sample_rate: int
    channels: int
    codec: str | None = None


class AudioProbeError(Exception):
    """Error probing audio file."""


async def probe_audio(
    file_path: Path,
    ffprobe_path: str = "ffprobe",
) -> AudioMetadata:
    """Get audio metadata using ffprobe.

    Args:
        file_path: Path to audio file
        ffprobe_path: Path to ffprobe binary

    Returns:
        AudioMetadata with file information

    Raises:
        AudioProbeError: If ffprobe fails or no audio stream found
    """
    cmd = [
        ffprobe_path,
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]

    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        error_msg = stderr.decode() if stderr else "Unknown error"
        raise AudioProbeError(f"ffprobe failed: {error_msg}")

    try:
        data = json.loads(stdout.decode())
    except json.JSONDecodeError as e:
        raise AudioProbeError(f"Invalid ffprobe output: {e}") from e

    # Find audio stream
    audio_stream = None
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "audio":
            audio_stream = stream
            break

    if not audio_stream:
        raise AudioProbeError("No audio stream found")

    # Get duration from format or stream
    duration = float(data.get("format", {}).get("duration", 0))
    if duration == 0:
        duration = float(audio_stream.get("duration", 0))

    return AudioMetadata(
        duration_seconds=duration,
        sample_rate=int(audio_stream.get("sample_rate", 0)),
        channels=int(audio_stream.get("channels", 0)),
        codec=audio_stream.get("codec_name"),
    )


def is_target_format(file_path: Path, metadata: AudioMetadata) -> bool:
    """Check if audio file is already in the target format.

    Target format: WAV, 16kHz sample rate, mono channel.

    Args:
        file_path: Path to audio file (checked for .wav extension)
        metadata: Audio metadata from probe_audio()

    Returns:
        True if file matches target format exactly
    """
    # Must be a .wav file
    if file_path.suffix.lower() != ".wav":
        return False

    return (
        metadata.sample_rate == TARGET_SAMPLE_RATE
        and metadata.channels == TARGET_CHANNELS
    )


async def check_target_format(
    file_path: Path,
    ffprobe_path: str = "ffprobe",
) -> tuple[bool, AudioMetadata | None]:
    """Check if audio file is in target format.

    Convenience function that probes and checks in one call.

    Args:
        file_path: Path to audio file
        ffprobe_path: Path to ffprobe binary

    Returns:
        Tuple of (is_target_format, metadata or None if probe failed)
    """
    # Quick check: must be .wav
    if file_path.suffix.lower() != ".wav":
        return False, None

    try:
        metadata = await probe_audio(file_path, ffprobe_path)
    except AudioProbeError:
        return False, None

    return is_target_format(file_path, metadata), metadata


def copy_audio_file(source: Path, dest: Path) -> None:
    """Copy audio file to destination (passthrough mode).

    Args:
        source: Source audio file
        dest: Destination path
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
