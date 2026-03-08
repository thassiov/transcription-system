"""Audio extraction using ffmpeg."""

import asyncio
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import structlog

from client.config import get_settings

logger = structlog.get_logger(__name__)

# Target audio format for transcription
TARGET_FORMAT = "wav"
TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1


@dataclass
class AudioInfo:
    """Information about extracted audio."""

    path: Path
    duration: float
    sample_rate: int
    channels: int
    format: str
    size_bytes: int


class ExtractionError(Exception):
    """Raised when audio extraction fails."""


async def get_media_info(input_path: Path) -> dict:
    """Get media information using ffprobe.

    Args:
        input_path: Path to media file

    Returns:
        Dict with format and stream information

    Raises:
        ExtractionError: If ffprobe fails
    """
    settings = get_settings()

    cmd = [
        settings.ffprobe_path,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]

    log = logger.bind(file=input_path.name)
    log.debug("running_ffprobe")

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    if proc.returncode != 0:
        error_msg = stderr.decode() if stderr else "Unknown error"
        log.error("ffprobe_failed", error=error_msg)
        raise ExtractionError(f"ffprobe failed: {error_msg}")

    try:
        return json.loads(stdout.decode())
    except json.JSONDecodeError as e:
        log.error("ffprobe_invalid_json", error=str(e))
        raise ExtractionError(f"Invalid ffprobe output: {e}") from e


async def get_duration(input_path: Path) -> float:
    """Get media duration in seconds.

    Args:
        input_path: Path to media file

    Returns:
        Duration in seconds

    Raises:
        ExtractionError: If duration cannot be determined
    """
    info = await get_media_info(input_path)

    # Try format duration first
    if "format" in info and "duration" in info["format"]:
        return float(info["format"]["duration"])

    # Fall back to first audio stream duration
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "audio" and "duration" in stream:
            return float(stream["duration"])

    raise ExtractionError("Could not determine media duration")


async def is_target_format(input_path: Path) -> bool:
    """Check if audio file is already in the target format.

    Target format: WAV, 16kHz sample rate, mono.

    Args:
        input_path: Path to audio file

    Returns:
        True if file matches target format exactly
    """
    log = logger.bind(file=input_path.name)

    # Must be a .wav file
    if input_path.suffix.lower() != ".wav":
        return False

    try:
        info = await get_media_info(input_path)
    except ExtractionError:
        return False

    # Find audio stream
    audio_stream = next(
        (s for s in info.get("streams", []) if s.get("codec_type") == "audio"),
        None,
    )

    if not audio_stream:
        return False

    sample_rate = int(audio_stream.get("sample_rate", 0))
    channels = int(audio_stream.get("channels", 0))

    is_target = sample_rate == TARGET_SAMPLE_RATE and channels == TARGET_CHANNELS

    if is_target:
        log.info("file_already_target_format", sample_rate=sample_rate, channels=channels)
    else:
        log.debug(
            "file_needs_conversion",
            current_sample_rate=sample_rate,
            current_channels=channels,
            target_sample_rate=TARGET_SAMPLE_RATE,
            target_channels=TARGET_CHANNELS,
        )

    return is_target


async def extract_audio(
    input_path: Path,
    output_dir: Path | None = None,
    progress_callback: Callable[..., None] | None = None,
) -> AudioInfo:
    """Extract audio from a media file.

    If the input is already WAV 16kHz mono, it's copied directly without
    re-encoding. Otherwise, extracts/converts to WAV format with the
    configured sample rate and channels.

    Args:
        input_path: Path to source media file
        output_dir: Directory for output file (uses temp if None)
        progress_callback: Optional callback for progress updates

    Returns:
        AudioInfo with path and metadata

    Raises:
        ExtractionError: If extraction fails
    """
    settings = get_settings()

    # Determine output path
    if output_dir is None:
        output_dir = Path(tempfile.mkdtemp(prefix="echo_audio_"))

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{input_path.stem}.{settings.audio_format}"

    log = logger.bind(
        input=input_path.name,
        output=str(output_path),
        format=settings.audio_format,
        sample_rate=settings.audio_sample_rate,
    )

    # Check if file is already in target format (passthrough mode)
    if await is_target_format(input_path):
        log.info("passthrough_mode", reason="file already in target format")

        # Copy file to output location
        shutil.copy2(input_path, output_path)

        # Get file info
        info = await get_media_info(output_path)
        duration = float(info.get("format", {}).get("duration", 0))
        size_bytes = output_path.stat().st_size

        audio_stream = next(
            (s for s in info.get("streams", []) if s.get("codec_type") == "audio"),
            {},
        )

        return AudioInfo(
            path=output_path,
            duration=duration,
            sample_rate=int(audio_stream.get("sample_rate", TARGET_SAMPLE_RATE)),
            channels=int(audio_stream.get("channels", TARGET_CHANNELS)),
            format=TARGET_FORMAT,
            size_bytes=size_bytes,
        )

    # Need conversion: use ffmpeg
    log.info("extracting_audio")

    # Get input duration for progress calculation
    try:
        total_duration = await get_duration(input_path)
    except ExtractionError:
        total_duration = None
        log.warning("could_not_get_duration")

    # Build ffmpeg command
    cmd = [
        settings.ffmpeg_path,
        "-y",  # Overwrite output
        "-i",
        str(input_path),
        "-vn",  # No video
        "-acodec",
        "pcm_s16le" if settings.audio_format == "wav" else "flac",
        "-ar",
        str(settings.audio_sample_rate),
        "-ac",
        str(settings.audio_channels),
        "-progress",
        "pipe:1",  # Progress to stdout
        str(output_path),
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    # Track progress from stdout
    current_time = 0.0
    if proc.stdout:
        while True:
            line = await proc.stdout.readline()
            if not line:
                break

            decoded = line.decode().strip()
            if decoded.startswith("out_time_ms="):
                try:
                    time_ms = int(decoded.split("=")[1])
                    current_time = time_ms / 1_000_000  # Convert to seconds

                    if progress_callback and total_duration:
                        percent = min(100, (current_time / total_duration) * 100)
                        await progress_callback(percent)
                except (ValueError, IndexError):
                    pass

    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        error_msg = stderr.decode() if stderr else "Unknown error"
        log.error("extraction_failed", error=error_msg)
        raise ExtractionError(f"ffmpeg failed: {error_msg}")

    if not output_path.exists():
        log.error("output_file_missing")
        raise ExtractionError("Output file was not created")

    # Get output file info
    output_info = await get_media_info(output_path)
    duration = float(output_info.get("format", {}).get("duration", 0))
    size_bytes = output_path.stat().st_size

    # Get stream info
    audio_stream = next(
        (s for s in output_info.get("streams", []) if s.get("codec_type") == "audio"),
        {},
    )

    audio_info = AudioInfo(
        path=output_path,
        duration=duration,
        sample_rate=int(audio_stream.get("sample_rate", settings.audio_sample_rate)),
        channels=int(audio_stream.get("channels", settings.audio_channels)),
        format=settings.audio_format,
        size_bytes=size_bytes,
    )

    log.info(
        "extraction_complete",
        duration=duration,
        size_mb=round(size_bytes / 1024 / 1024, 2),
    )

    return audio_info


async def cleanup_audio(audio_path: Path) -> None:
    """Remove extracted audio file.

    Args:
        audio_path: Path to audio file to delete
    """
    try:
        if audio_path.exists():
            audio_path.unlink()
            logger.debug("cleaned_up_audio", path=str(audio_path))

            # Also remove parent dir if empty and is a temp dir
            parent = audio_path.parent
            if parent.name.startswith("echo_audio_") and not any(parent.iterdir()):
                parent.rmdir()
                logger.debug("cleaned_up_temp_dir", path=str(parent))
    except OSError as e:
        logger.warning("cleanup_failed", path=str(audio_path), error=str(e))
