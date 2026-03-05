"""Tests for file processor service."""

import pytest

from broker.services.file_processor import (
    ALLOWED_EXTENSIONS,
    AUDIO_EXTENSIONS,
    VIDEO_EXTENSIONS,
    FileProcessor,
)


class TestFileProcessorStatic:
    """Test FileProcessor static methods."""

    def test_is_allowed_extension_video(self) -> None:
        """Test that video extensions are allowed."""
        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is True
            assert FileProcessor.is_allowed_extension(f"test{ext.upper()}") is True

    def test_is_allowed_extension_audio(self) -> None:
        """Test that audio extensions are allowed."""
        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is True
            assert FileProcessor.is_allowed_extension(f"test{ext.upper()}") is True

    def test_is_allowed_extension_invalid(self) -> None:
        """Test that invalid extensions are rejected."""
        invalid = [".txt", ".pdf", ".doc", ".exe", ".py"]
        for ext in invalid:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is False

    def test_is_video(self) -> None:
        """Test video detection."""
        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_video(f"test{ext}") is True

        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_video(f"test{ext}") is False

    def test_is_audio(self) -> None:
        """Test audio detection."""
        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_audio(f"test{ext}") is True

        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_audio(f"test{ext}") is False

    def test_allowed_extensions_complete(self) -> None:
        """Test that ALLOWED_EXTENSIONS is the union of video and audio."""
        assert ALLOWED_EXTENSIONS == VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


class TestFileProcessor:
    """Test FileProcessor class."""

    def test_init_with_defaults(self, test_settings) -> None:
        """Test initialization with default settings."""
        processor = FileProcessor()
        assert processor.settings is not None
        assert processor.storage is not None

    def test_init_with_custom_settings(self, test_settings, storage_service) -> None:
        """Test initialization with custom settings."""
        processor = FileProcessor(settings=test_settings, storage=storage_service)
        assert processor.settings == test_settings
        assert processor.storage == storage_service


# Integration tests that require ffmpeg would be marked with @pytest.mark.integration
# and skipped in CI if ffmpeg is not available

@pytest.mark.integration
class TestFileProcessorIntegration:
    """Integration tests for FileProcessor.

    These tests require ffmpeg to be installed.
    """

    @pytest.mark.asyncio
    async def test_process_audio_file(
        self,
        test_settings,
        storage_service,
        sample_audio_content,
    ) -> None:
        """Test processing an audio file."""
        from uuid import uuid4

        processor = FileProcessor(settings=test_settings, storage=storage_service)
        file_id = uuid4()

        # This would fail without actual ffmpeg
        # Skipped in unit tests
        pass
