"""Tests for configuration module."""

from pathlib import Path

import pytest

from broker.config import Settings


class TestSettings:
    """Test Settings class."""

    def test_default_values(self) -> None:
        """Test that default values are set correctly."""
        settings = Settings()

        assert settings.host == "0.0.0.0"
        assert settings.port == 8080
        assert settings.debug is False
        assert settings.log_level == "INFO"
        assert settings.log_format == "json"
        assert settings.audio_format == "wav"
        assert settings.audio_sample_rate == 16000
        assert settings.audio_channels == 1

    def test_storage_dir_conversion(self) -> None:
        """Test that storage_dir is converted to Path."""
        settings = Settings(storage_dir="/tmp/test")
        assert isinstance(settings.storage_dir, Path)
        assert settings.storage_dir == Path("/tmp/test")

    def test_max_upload_size_bytes(self) -> None:
        """Test max_upload_size_bytes property."""
        settings = Settings(max_upload_size_mb=100)
        assert settings.max_upload_size_bytes == 100 * 1024 * 1024

    def test_storage_quota_bytes(self) -> None:
        """Test storage_quota_bytes property."""
        settings = Settings(storage_quota_gb=50)
        assert settings.storage_quota_bytes == 50 * 1024 * 1024 * 1024

    def test_database_url_validation(self) -> None:
        """Test that database URL is validated."""
        settings = Settings(
            database_url="postgresql://user:pass@host:5432/db"
        )
        assert "postgresql" in str(settings.database_url)

    def test_env_prefix(self) -> None:
        """Test that environment variables with ECHO_ prefix work."""
        import os

        os.environ["ECHO_PORT"] = "9000"
        os.environ["ECHO_DEBUG"] = "true"

        try:
            settings = Settings()
            assert settings.port == 9000
            assert settings.debug is True
        finally:
            del os.environ["ECHO_PORT"]
            del os.environ["ECHO_DEBUG"]
