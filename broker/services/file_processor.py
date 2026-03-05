"""File processing service - audio extraction and metadata."""

import asyncio
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from broker.config import Settings, get_settings
from broker.logging import get_logger
from broker.services.storage import StorageService, get_storage_service

logger = get_logger(__name__)


# Supported file extensions
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus"}
ALLOWED_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


@dataclass
class AudioInfo:
    """Information about extracted/processed audio."""

    duration_seconds: float
    sample_rate: int
    channels: int
    format: str
    path: Path


@dataclass
class ProcessedFile:
    """Result of file processing."""

    file_id: UUID
    original_name: str
    original_size: int
    checksum: str
    audio_info: AudioInfo
    storage_dir: Path


class FileProcessingError(Exception):
    """Error during file processing."""


class FileProcessor:
    """Processes uploaded files - extracts audio and metadata.

    For video files: extracts audio track using ffmpeg
    For audio files: converts to target format if needed
    """

    def __init__(
        self,
        settings: Settings | None = None,
        storage: StorageService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.storage = storage or get_storage_service()

    @staticmethod
    def is_allowed_extension(filename: str) -> bool:
        """Check if file extension is allowed."""
        ext = Path(filename).suffix.lower()
        return ext in ALLOWED_EXTENSIONS

    @staticmethod
    def is_video(filename: str) -> bool:
        """Check if file is a video (needs audio extraction)."""
        ext = Path(filename).suffix.lower()
        return ext in VIDEO_EXTENSIONS

    @staticmethod
    def is_audio(filename: str) -> bool:
        """Check if file is already audio."""
        ext = Path(filename).suffix.lower()
        return ext in AUDIO_EXTENSIONS

    async def process(
        self,
        file_id: UUID,
        content: bytes,
        original_name: str,
    ) -> ProcessedFile:
        """Process an uploaded file.

        1. Save original file
        2. Extract/convert audio
        3. Get audio metadata
        4. Save audio to storage

        Args:
            file_id: Unique identifier for the file
            content: File content as bytes
            original_name: Original filename

        Returns:
            ProcessedFile with all metadata

        Raises:
            FileProcessingError: If processing fails
        """
        log = logger.bind(file_id=str(file_id), original_name=original_name)
        log.info("Processing file", size_bytes=len(content))

        # Validate extension
        if not self.is_allowed_extension(original_name):
            ext = Path(original_name).suffix
            raise FileProcessingError(
                f"File type '{ext}' not supported. "
                f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )

        # Compute checksum
        checksum = self.storage.compute_checksum(content)

        # Save original
        original_path = await self.storage.save_upload(file_id, content, original_name)

        try:
            # Extract/convert audio
            audio_info = await self._extract_audio(original_path, file_id)

            # Save metadata
            metadata = {
                "original_name": original_name,
                "original_size": len(content),
                "checksum": checksum,
                "duration_seconds": audio_info.duration_seconds,
                "sample_rate": audio_info.sample_rate,
                "channels": audio_info.channels,
                "audio_format": audio_info.format,
            }

            metadata_path = self.storage.get_file_dir(file_id) / "metadata.json"
            metadata_path.write_text(json.dumps(metadata, indent=2))

            log.info(
                "File processed",
                duration_seconds=audio_info.duration_seconds,
                is_video=self.is_video(original_name),
            )

            return ProcessedFile(
                file_id=file_id,
                original_name=original_name,
                original_size=len(content),
                checksum=checksum,
                audio_info=audio_info,
                storage_dir=self.storage.get_file_dir(file_id),
            )

        except Exception as e:
            # Clean up on failure
            await self.storage.delete_file(file_id)
            log.error("File processing failed", error=str(e))
            raise FileProcessingError(f"Failed to process file: {e}") from e

    async def _extract_audio(self, source_path: Path, file_id: UUID) -> AudioInfo:
        """Extract audio from video or convert audio format.

        Args:
            source_path: Path to source file
            file_id: File ID for storage

        Returns:
            AudioInfo with metadata
        """
        # Create temp file for extraction
        with tempfile.NamedTemporaryFile(
            suffix=f".{self.settings.audio_format}",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)

        try:
            # Build ffmpeg command
            cmd = [
                self.settings.ffmpeg_path,
                "-i",
                str(source_path),
                "-vn",  # No video
                "-acodec",
                "pcm_s16le" if self.settings.audio_format == "wav" else "flac",
                "-ar",
                str(self.settings.audio_sample_rate),
                "-ac",
                str(self.settings.audio_channels),
                "-y",  # Overwrite
                str(tmp_path),
            ]

            # Run ffmpeg
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await process.communicate()

            if process.returncode != 0:
                raise FileProcessingError(f"ffmpeg failed: {stderr.decode()}")

            # Get audio info using ffprobe
            audio_info = await self._get_audio_info(tmp_path)

            # Move to storage
            await self.storage.save_source_audio(file_id, tmp_path)

            return audio_info

        finally:
            # Clean up temp file if it still exists
            if tmp_path.exists():
                tmp_path.unlink()

    async def _get_audio_info(self, audio_path: Path) -> AudioInfo:
        """Get audio file metadata using ffprobe.

        Args:
            audio_path: Path to audio file

        Returns:
            AudioInfo with metadata
        """
        cmd = [
            self.settings.ffprobe_path,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(audio_path),
        ]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            raise FileProcessingError(f"ffprobe failed: {stderr.decode()}")

        data = json.loads(stdout.decode())

        # Find audio stream
        audio_stream = None
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "audio":
                audio_stream = stream
                break

        if not audio_stream:
            raise FileProcessingError("No audio stream found")

        # Get duration from format or stream
        duration = float(data.get("format", {}).get("duration", 0))
        if duration == 0:
            duration = float(audio_stream.get("duration", 0))

        return AudioInfo(
            duration_seconds=duration,
            sample_rate=int(audio_stream.get("sample_rate", self.settings.audio_sample_rate)),
            channels=int(audio_stream.get("channels", self.settings.audio_channels)),
            format=self.settings.audio_format,
            path=audio_path,
        )


# Global instance
_file_processor: FileProcessor | None = None


def get_file_processor() -> FileProcessor:
    """Get the global file processor instance."""
    global _file_processor  # noqa: PLW0603
    if _file_processor is None:
        _file_processor = FileProcessor()
    return _file_processor
