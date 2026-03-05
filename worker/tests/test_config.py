"""Tests for worker configuration."""

from pathlib import Path

import pytest

from worker.config import Settings


class TestSettings:
    """Test Settings class."""

    def test_default_values(self) -> None:
        """Test that default values are set correctly."""
        settings = Settings()

        assert settings.broker_url == "http://broker.echo.grid.local:8080"
        assert settings.speaches_url == "http://localhost:8000"
        assert settings.log_level == "INFO"
        assert settings.log_format == "json"

    def test_temp_dir_is_path(self) -> None:
        """Test that temp_dir is a Path."""
        settings = Settings()
        assert isinstance(settings.temp_dir, Path)

    def test_env_prefix(self) -> None:
        """Test that environment variables with ECHO_WORKER_ prefix work."""
        import os

        os.environ["ECHO_WORKER_BROKER_URL"] = "http://test:9000"
        os.environ["ECHO_WORKER_LOG_LEVEL"] = "DEBUG"

        try:
            settings = Settings()
            assert settings.broker_url == "http://test:9000"
            assert settings.log_level == "DEBUG"
        finally:
            del os.environ["ECHO_WORKER_BROKER_URL"]
            del os.environ["ECHO_WORKER_LOG_LEVEL"]

    def test_custom_whisper_model(self) -> None:
        """Test custom whisper model setting."""
        settings = Settings(whisper_model="large-v3")
        assert settings.whisper_model == "large-v3"
