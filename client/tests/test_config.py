"""Tests for client configuration."""

from pathlib import Path

import pytest

from client.config import Settings, configure, get_settings


class TestSettings:
    """Test Settings class."""

    def test_default_values(self) -> None:
        """Test default configuration values."""
        settings = Settings()

        assert settings.broker_url == "http://broker.echo.grid.local:8080"
        assert settings.broker_timeout == 300
        assert settings.data_dir == Path("/data")
        assert settings.registry_dir == Path("/registry")
        assert settings.poll_interval == 30
        assert settings.concurrent_uploads == 2
        assert settings.audio_format == "wav"
        assert settings.audio_sample_rate == 16000
        assert settings.audio_channels == 1
        assert settings.move_original is True
        assert settings.output_formats == ["json", "srt", "txt"]
        assert settings.log_level == "INFO"

    def test_registry_db_path(self) -> None:
        """Test registry_db_path property."""
        settings = Settings(registry_dir=Path("/test/registry"))
        assert settings.registry_db_path == Path("/test/registry/registry.db")

    def test_custom_values(self) -> None:
        """Test custom configuration values."""
        settings = Settings(
            broker_url="http://localhost:8080",
            poll_interval=60,
            audio_format="flac",
            move_original=False,
        )

        assert settings.broker_url == "http://localhost:8080"
        assert settings.poll_interval == 60
        assert settings.audio_format == "flac"
        assert settings.move_original is False

    def test_concurrent_uploads_validation(self) -> None:
        """Test concurrent_uploads validation."""
        # Valid values
        Settings(concurrent_uploads=1)
        Settings(concurrent_uploads=10)

        # Invalid values
        with pytest.raises(ValueError):
            Settings(concurrent_uploads=0)

        with pytest.raises(ValueError):
            Settings(concurrent_uploads=11)


class TestConfigure:
    """Test configure and get_settings functions."""

    def test_configure_overrides_settings(self) -> None:
        """Test that configure() overrides global settings."""
        custom_settings = Settings(broker_url="http://custom:8080")
        configure(custom_settings)

        assert get_settings().broker_url == "http://custom:8080"

    def test_get_settings_returns_singleton(self) -> None:
        """Test that get_settings returns the same instance."""
        # Reset by configuring with defaults
        configure(Settings())

        settings1 = get_settings()
        settings2 = get_settings()

        assert settings1 is settings2
