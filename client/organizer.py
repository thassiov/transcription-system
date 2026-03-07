"""Output organization for completed transcriptions."""

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import structlog

from client.broker_client import TranscriptionResult
from client.config import get_settings

logger = structlog.get_logger(__name__)


class OrganizeError(Exception):
    """Raised when output organization fails."""


def organize_output(
    original_path: Path,
    result: TranscriptionResult,
    move_original: bool | None = None,
) -> Path:
    """Organize transcription output for a completed file.

    Creates an output directory alongside the original file with the same
    stem name. Moves the original file into the directory and saves all
    transcript files.

    Directory structure:
        original_path.parent/
        └── {original_stem}/
            ├── {original_name}  (moved here if move_original=True)
            ├── transcript.json
            ├── transcript.srt
            ├── transcript.txt
            └── metadata.json

    Args:
        original_path: Path to the original media file
        result: TranscriptionResult with files and metadata
        move_original: Whether to move original into output dir (uses settings if None)

    Returns:
        Path to the output directory

    Raises:
        OrganizeError: If organization fails
    """
    if move_original is None:
        move_original = get_settings().move_original

    log = logger.bind(
        file=original_path.name,
        job_id=result.job_id,
        move_original=move_original,
    )
    log.info("organizing_output")

    # Create output directory
    output_dir = original_path.parent / original_path.stem
    try:
        output_dir.mkdir(exist_ok=True)
    except OSError as e:
        log.error("failed_to_create_output_dir", error=str(e))
        raise OrganizeError(f"Failed to create output directory: {e}") from e

    # Move original file if configured
    if move_original and original_path.exists():
        new_original_path = output_dir / original_path.name
        try:
            shutil.move(str(original_path), str(new_original_path))
            log.debug("moved_original", dest=str(new_original_path))
        except OSError as e:
            log.error("failed_to_move_original", error=str(e))
            # Non-fatal - continue with transcript files

    # Save transcript files
    for fmt, content in result.files.items():
        output_path = output_dir / f"transcript.{fmt}"
        try:
            output_path.write_text(content)
            log.debug("saved_transcript", format=fmt, size=len(content))
        except OSError as e:
            log.error("failed_to_save_transcript", format=fmt, error=str(e))
            raise OrganizeError(f"Failed to save transcript.{fmt}: {e}") from e

    # Build and save metadata
    metadata = build_metadata(original_path, result)
    metadata_path = output_dir / "metadata.json"
    try:
        metadata_path.write_text(json.dumps(metadata, indent=2))
        log.debug("saved_metadata")
    except OSError as e:
        log.warning("failed_to_save_metadata", error=str(e))
        # Non-fatal - transcripts are the important part

    log.info("output_organized", output_dir=str(output_dir))
    return output_dir


def build_metadata(original_path: Path, result: TranscriptionResult) -> dict:
    """Build metadata dict for a processed file.

    Args:
        original_path: Path to the original media file
        result: TranscriptionResult with processing info

    Returns:
        Metadata dictionary
    """
    # Get file info
    try:
        file_size = original_path.stat().st_size if original_path.exists() else None
    except OSError:
        file_size = None

    return {
        "original_file": original_path.name,
        "job_id": result.job_id,
        "file_id": result.file_id,
        "broker_url": result.metadata.get("broker_url"),
        "source": {
            "file_size_bytes": file_size,
            "duration_seconds": result.metadata.get("source", {}).get("duration_seconds"),
            "format": original_path.suffix.lstrip("."),
        },
        "processing": {
            "submitted_at": result.metadata.get("processing", {}).get("created_at"),
            "completed_at": result.metadata.get("processing", {}).get("completed_at"),
            "processing_time_seconds": result.metadata.get("processing", {}).get(
                "processing_time_seconds"
            ),
            "organized_at": datetime.now(UTC).isoformat(),
        },
        "result": {
            "language": result.language,
            "speakers": result.speakers,
            "word_count": result.word_count,
            "segment_count": result.segment_count,
        },
    }


def is_already_organized(path: Path) -> bool:
    """Check if a file is already in an organized output directory.

    Args:
        path: Path to check

    Returns:
        True if file is in an output directory
    """
    # Check if parent directory contains transcript files
    parent = path.parent
    transcript_indicators = [
        "transcript.json",
        "transcript.srt",
        "transcript.txt",
        "metadata.json",
    ]

    return any((parent / indicator).exists() for indicator in transcript_indicators)


def cleanup_temp_files(paths: list[Path]) -> None:
    """Remove temporary files created during processing.

    Args:
        paths: List of paths to remove
    """
    for path in paths:
        try:
            if path.exists():
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                logger.debug("cleaned_up_temp", path=str(path))
        except OSError as e:
            logger.warning("cleanup_failed", path=str(path), error=str(e))


def get_output_dir_for_file(original_path: Path) -> Path:
    """Get the expected output directory path for a file.

    Args:
        original_path: Path to the original file

    Returns:
        Expected output directory path
    """
    return original_path.parent / original_path.stem


def output_exists(original_path: Path) -> bool:
    """Check if output already exists for a file.

    Args:
        original_path: Path to the original file

    Returns:
        True if output directory exists with transcript files
    """
    output_dir = get_output_dir_for_file(original_path)

    if not output_dir.exists():
        return False

    # Check for transcript files
    return (output_dir / "transcript.json").exists() or (output_dir / "transcript.srt").exists()
