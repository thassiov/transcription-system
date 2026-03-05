"""Storage service for file management."""

import hashlib
import shutil
from pathlib import Path
from uuid import UUID

from broker.config import Settings, get_settings
from broker.logging import get_logger

logger = get_logger(__name__)


class StorageService:
    """Manages file storage on disk.

    Directory structure:
        {storage_dir}/
            {file_id}/
                original.{ext}   # Original uploaded file (optional)
                source.wav       # Extracted audio
                metadata.json    # File metadata
                outputs/
                    transcript.json
                    transcript.srt
                    transcript.txt
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.base_dir = self.settings.storage_dir

    def get_file_dir(self, file_id: UUID) -> Path:
        """Get the directory for a file."""
        return self.base_dir / str(file_id)

    def get_source_path(self, file_id: UUID) -> Path:
        """Get the path to the extracted audio source."""
        return self.get_file_dir(file_id) / f"source.{self.settings.audio_format}"

    def get_output_dir(self, file_id: UUID) -> Path:
        """Get the outputs directory for a file."""
        return self.get_file_dir(file_id) / "outputs"

    def get_output_path(self, file_id: UUID, format_ext: str) -> Path:
        """Get the path to a specific output file."""
        return self.get_output_dir(file_id) / f"transcript.{format_ext}"

    def ensure_file_dir(self, file_id: UUID) -> Path:
        """Create and return the file directory."""
        file_dir = self.get_file_dir(file_id)
        file_dir.mkdir(parents=True, exist_ok=True)
        return file_dir

    def ensure_output_dir(self, file_id: UUID) -> Path:
        """Create and return the outputs directory."""
        output_dir = self.get_output_dir(file_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    async def save_upload(self, file_id: UUID, content: bytes, original_name: str) -> Path:
        """Save an uploaded file.

        Args:
            file_id: Unique identifier for the file
            content: File content as bytes
            original_name: Original filename

        Returns:
            Path to saved file
        """
        file_dir = self.ensure_file_dir(file_id)
        ext = Path(original_name).suffix.lower()
        original_path = file_dir / f"original{ext}"

        original_path.write_bytes(content)

        logger.info(
            "Saved upload",
            file_id=str(file_id),
            path=str(original_path),
            size_bytes=len(content),
        )
        return original_path

    async def save_source_audio(self, file_id: UUID, audio_path: Path) -> Path:
        """Move extracted audio to storage.

        Args:
            file_id: Unique identifier for the file
            audio_path: Path to extracted audio (will be moved)

        Returns:
            Path to saved audio
        """
        self.ensure_file_dir(file_id)
        source_path = self.get_source_path(file_id)

        shutil.move(str(audio_path), str(source_path))

        logger.info(
            "Saved source audio",
            file_id=str(file_id),
            path=str(source_path),
        )
        return source_path

    async def save_output(self, file_id: UUID, format_ext: str, content: str | bytes) -> Path:
        """Save a transcription output file.

        Args:
            file_id: Unique identifier for the file
            format_ext: File extension (json, srt, txt, vtt)
            content: File content

        Returns:
            Path to saved file
        """
        self.ensure_output_dir(file_id)
        output_path = self.get_output_path(file_id, format_ext)

        if isinstance(content, str):
            output_path.write_text(content, encoding="utf-8")
        else:
            output_path.write_bytes(content)

        logger.debug(
            "Saved output",
            file_id=str(file_id),
            format=format_ext,
            path=str(output_path),
        )
        return output_path

    async def read_source(self, file_id: UUID) -> bytes:
        """Read the source audio file.

        Args:
            file_id: Unique identifier for the file

        Returns:
            Audio file content

        Raises:
            FileNotFoundError: If source file doesn't exist
        """
        source_path = self.get_source_path(file_id)
        if not source_path.exists():
            raise FileNotFoundError(f"Source audio not found: {file_id}")
        return source_path.read_bytes()

    async def read_output(self, file_id: UUID, format_ext: str) -> str:
        """Read a transcription output file.

        Args:
            file_id: Unique identifier for the file
            format_ext: File extension (json, srt, txt, vtt)

        Returns:
            File content as string

        Raises:
            FileNotFoundError: If output file doesn't exist
        """
        output_path = self.get_output_path(file_id, format_ext)
        if not output_path.exists():
            raise FileNotFoundError(f"Output not found: {file_id}/{format_ext}")
        return output_path.read_text(encoding="utf-8")

    async def delete_file(self, file_id: UUID) -> bool:
        """Delete all files for a file ID.

        Args:
            file_id: Unique identifier for the file

        Returns:
            True if deleted, False if not found
        """
        file_dir = self.get_file_dir(file_id)
        if not file_dir.exists():
            return False

        shutil.rmtree(file_dir)
        logger.info("Deleted file", file_id=str(file_id))
        return True

    def file_exists(self, file_id: UUID) -> bool:
        """Check if a file exists in storage."""
        return self.get_file_dir(file_id).exists()

    def source_exists(self, file_id: UUID) -> bool:
        """Check if source audio exists."""
        return self.get_source_path(file_id).exists()

    def output_exists(self, file_id: UUID, format_ext: str) -> bool:
        """Check if an output file exists."""
        return self.get_output_path(file_id, format_ext).exists()

    def get_storage_usage(self) -> tuple[int, int]:
        """Get storage usage in bytes.

        Returns:
            Tuple of (used_bytes, total_bytes)
        """
        if not self.base_dir.exists():
            return 0, self.settings.storage_quota_bytes

        total_size = sum(f.stat().st_size for f in self.base_dir.rglob("*") if f.is_file())
        return total_size, self.settings.storage_quota_bytes

    def check_quota(self, additional_bytes: int = 0) -> bool:
        """Check if there's enough storage quota.

        Args:
            additional_bytes: Additional space needed

        Returns:
            True if enough space available
        """
        used, total = self.get_storage_usage()
        return (used + additional_bytes) <= total

    @staticmethod
    def compute_checksum(content: bytes) -> str:
        """Compute SHA-256 checksum of content."""
        return hashlib.sha256(content).hexdigest()


# Global instance
_storage_service: StorageService | None = None


def get_storage_service() -> StorageService:
    """Get the global storage service instance."""
    global _storage_service  # noqa: PLW0603
    if _storage_service is None:
        _storage_service = StorageService()
    return _storage_service
