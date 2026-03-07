"""Directory scanner for video/audio files."""

import hashlib
from pathlib import Path

import structlog

from client.config import get_settings
from client.registry import FileRecord, FileStatus, Registry

logger = structlog.get_logger(__name__)

# Supported file extensions
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg"}
SUPPORTED_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


def is_supported_file(path: Path) -> bool:
    """Check if a file has a supported extension.

    Args:
        path: Path to check

    Returns:
        True if supported video/audio file
    """
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS


def is_in_output_dir(path: Path, data_dir: Path) -> bool:
    """Check if a file is inside an output directory.

    Output directories are created alongside processed files with
    the same name as the file (without extension). Files inside
    these directories should be skipped.

    Args:
        path: File path to check
        data_dir: Root data directory

    Returns:
        True if file is inside an output directory
    """
    # Get the parent directory name
    parent = path.parent

    # If parent is the data_dir, this is a top-level file (not in output dir)
    if parent == data_dir:
        return False

    # Check if a video/audio file exists that matches the parent directory name
    # e.g., if path is /data/recording/recording.mkv, check if /data/recording.mkv exists
    parent.parent / f"{parent.name}"

    # Check all supported extensions
    for ext in SUPPORTED_EXTENSIONS:
        if (parent.parent / f"{parent.name}{ext}").exists():
            return True

    # Also check if the file's grandparent is the data_dir and the parent
    # looks like an output directory (has transcript files)
    if parent.parent == data_dir:
        transcript_indicators = [
            "transcript.json",
            "transcript.srt",
            "transcript.txt",
            "metadata.json",
        ]
        for indicator in transcript_indicators:
            if (parent / indicator).exists():
                return True

    return False


def compute_file_hash(path: Path, chunk_size: int = 8192) -> str:
    """Compute SHA256 hash of a file.

    Args:
        path: Path to file
        chunk_size: Read chunk size

    Returns:
        Hex-encoded SHA256 hash
    """
    sha256 = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(chunk_size):
            sha256.update(chunk)
    return sha256.hexdigest()


def scan_directory(data_dir: Path | None = None) -> list[Path]:
    """Scan directory for video/audio files.

    Finds all supported files in the directory, excluding those
    that are already in output directories.

    Args:
        data_dir: Directory to scan (uses settings if None)

    Returns:
        List of file paths
    """
    if data_dir is None:
        data_dir = get_settings().data_dir

    files: list[Path] = []

    log = logger.bind(data_dir=str(data_dir))
    log.debug("scanning_directory")

    if not data_dir.exists():
        log.warning("directory_not_found")
        return files

    for path in data_dir.iterdir():
        if is_supported_file(path) and not is_in_output_dir(path, data_dir):
            files.append(path)
            log.debug("found_file", file=path.name, size=path.stat().st_size)

    log.info("scan_complete", file_count=len(files))
    return sorted(files, key=lambda p: p.name)


def sync_with_registry(
    files: list[Path],
    registry: Registry,
    compute_hash: bool = False,
) -> tuple[list[Path], list[FileRecord]]:
    """Sync discovered files with the registry.

    For each file:
    - If new, add to registry as pending
    - If pending/failed, include for processing
    - If processing, include for status check
    - If completed, skip

    Args:
        files: List of discovered file paths
        registry: Registry instance
        compute_hash: Whether to compute file hashes (slow)

    Returns:
        Tuple of (files_to_process, records_to_check)
    """
    to_process: list[Path] = []
    to_check: list[FileRecord] = []

    log = logger.bind(file_count=len(files))
    log.debug("syncing_with_registry")

    for path in files:
        record = registry.get_by_path(path)

        if record is None:
            # New file - add to registry
            file_size = path.stat().st_size
            file_hash = compute_file_hash(path) if compute_hash else None

            registry.add(path, file_size=file_size, file_hash=file_hash)
            to_process.append(path)

            logger.debug("new_file_registered", file=path.name, size=file_size)

        elif record.status == FileStatus.PENDING:
            # Already known, still pending - process it
            to_process.append(path)

        elif record.status == FileStatus.FAILED:
            # Failed - retry
            to_process.append(path)
            logger.info("retrying_failed_file", file=path.name, error=record.error)

        elif record.status == FileStatus.PROCESSING:
            # In progress on broker - need to check status
            to_check.append(record)

        elif record.status in (FileStatus.EXTRACTING, FileStatus.UPLOADING):
            # Interrupted during local processing - retry
            registry.update_status(path, FileStatus.PENDING)
            to_process.append(path)
            logger.info(
                "retrying_interrupted_file", file=path.name, previous_status=record.status.value
            )

        # COMPLETED files are skipped

    log.info(
        "sync_complete",
        to_process=len(to_process),
        to_check=len(to_check),
    )

    return to_process, to_check
