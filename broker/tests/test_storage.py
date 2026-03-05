"""Tests for storage service."""

from pathlib import Path
from uuid import uuid4

import pytest

from broker.config import Settings
from broker.services.storage import StorageService


class TestStorageService:
    """Test StorageService class."""

    def test_get_file_dir(self, storage_service: StorageService) -> None:
        """Test getting file directory path."""
        file_id = uuid4()
        file_dir = storage_service.get_file_dir(file_id)

        assert file_dir == storage_service.base_dir / str(file_id)

    def test_get_source_path(self, storage_service: StorageService) -> None:
        """Test getting source audio path."""
        file_id = uuid4()
        source_path = storage_service.get_source_path(file_id)

        assert source_path == storage_service.base_dir / str(file_id) / "source.wav"

    def test_get_output_dir(self, storage_service: StorageService) -> None:
        """Test getting output directory path."""
        file_id = uuid4()
        output_dir = storage_service.get_output_dir(file_id)

        assert output_dir == storage_service.base_dir / str(file_id) / "outputs"

    def test_get_output_path(self, storage_service: StorageService) -> None:
        """Test getting output file path."""
        file_id = uuid4()

        json_path = storage_service.get_output_path(file_id, "json")
        assert json_path.name == "transcript.json"

        srt_path = storage_service.get_output_path(file_id, "srt")
        assert srt_path.name == "transcript.srt"

    def test_ensure_file_dir_creates_directory(
        self, storage_service: StorageService
    ) -> None:
        """Test that ensure_file_dir creates the directory."""
        file_id = uuid4()
        file_dir = storage_service.ensure_file_dir(file_id)

        assert file_dir.exists()
        assert file_dir.is_dir()

    def test_ensure_output_dir_creates_directory(
        self, storage_service: StorageService
    ) -> None:
        """Test that ensure_output_dir creates the outputs directory."""
        file_id = uuid4()
        output_dir = storage_service.ensure_output_dir(file_id)

        assert output_dir.exists()
        assert output_dir.is_dir()
        assert output_dir.name == "outputs"

    @pytest.mark.asyncio
    async def test_save_upload(
        self, storage_service: StorageService, sample_audio_content: bytes
    ) -> None:
        """Test saving an uploaded file."""
        file_id = uuid4()
        original_name = "test.wav"

        path = await storage_service.save_upload(file_id, sample_audio_content, original_name)

        assert path.exists()
        assert path.name == "original.wav"
        assert path.read_bytes() == sample_audio_content

    @pytest.mark.asyncio
    async def test_save_output_string(self, storage_service: StorageService) -> None:
        """Test saving a string output."""
        file_id = uuid4()
        content = "Hello, world!"

        path = await storage_service.save_output(file_id, "txt", content)

        assert path.exists()
        assert path.read_text() == content

    @pytest.mark.asyncio
    async def test_save_output_bytes(self, storage_service: StorageService) -> None:
        """Test saving bytes output."""
        file_id = uuid4()
        content = b'{"text": "test"}'

        path = await storage_service.save_output(file_id, "json", content)

        assert path.exists()
        assert path.read_bytes() == content

    @pytest.mark.asyncio
    async def test_read_output(self, storage_service: StorageService) -> None:
        """Test reading an output file."""
        file_id = uuid4()
        content = '{"text": "test transcript"}'

        # Save first
        await storage_service.save_output(file_id, "json", content)

        # Read back
        read_content = await storage_service.read_output(file_id, "json")
        assert read_content == content

    @pytest.mark.asyncio
    async def test_read_output_not_found(self, storage_service: StorageService) -> None:
        """Test reading a non-existent output file raises error."""
        file_id = uuid4()

        with pytest.raises(FileNotFoundError):
            await storage_service.read_output(file_id, "json")

    @pytest.mark.asyncio
    async def test_delete_file(
        self, storage_service: StorageService, sample_audio_content: bytes
    ) -> None:
        """Test deleting a file."""
        file_id = uuid4()

        # Create file first
        await storage_service.save_upload(file_id, sample_audio_content, "test.wav")
        assert storage_service.file_exists(file_id)

        # Delete
        result = await storage_service.delete_file(file_id)

        assert result is True
        assert not storage_service.file_exists(file_id)

    @pytest.mark.asyncio
    async def test_delete_file_not_found(self, storage_service: StorageService) -> None:
        """Test deleting a non-existent file returns False."""
        file_id = uuid4()

        result = await storage_service.delete_file(file_id)

        assert result is False

    def test_file_exists(
        self, storage_service: StorageService, temp_storage_dir: Path
    ) -> None:
        """Test file_exists method."""
        file_id = uuid4()

        # Initially doesn't exist
        assert not storage_service.file_exists(file_id)

        # Create directory
        storage_service.ensure_file_dir(file_id)

        # Now exists
        assert storage_service.file_exists(file_id)

    def test_get_storage_usage(
        self, storage_service: StorageService, temp_storage_dir: Path
    ) -> None:
        """Test getting storage usage."""
        used, total = storage_service.get_storage_usage()

        assert used >= 0
        assert total > 0

    def test_check_quota_with_space(self, storage_service: StorageService) -> None:
        """Test check_quota with available space."""
        assert storage_service.check_quota(1024) is True

    def test_check_quota_exceeded(
        self, storage_service: StorageService, test_settings: Settings
    ) -> None:
        """Test check_quota when quota would be exceeded."""
        # Request more than quota
        huge_size = test_settings.storage_quota_bytes + 1

        assert storage_service.check_quota(huge_size) is False

    def test_compute_checksum(self) -> None:
        """Test computing SHA-256 checksum."""
        content = b"Hello, world!"
        checksum = StorageService.compute_checksum(content)

        assert len(checksum) == 64  # SHA-256 hex is 64 characters
        assert checksum == "315f5bdb76d078c43b8ac0064e4a0164612b1fce77c869345bfc94c75894edd3"

    def test_compute_checksum_deterministic(self) -> None:
        """Test that checksum is deterministic."""
        content = b"Test content"

        checksum1 = StorageService.compute_checksum(content)
        checksum2 = StorageService.compute_checksum(content)

        assert checksum1 == checksum2
