"""Worker configuration using pydantic-settings."""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Worker configuration.

    All settings can be overridden via environment variables with ECHO_WORKER_ prefix.
    """

    model_config = SettingsConfigDict(
        env_prefix="ECHO_WORKER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # PostgreSQL connection
    database_url: str = Field(
        default="postgresql://echo:echo@postgres.grid.local:5432/echo",
        description="PostgreSQL connection URL",
    )

    # Broker URL
    broker_url: str = Field(
        default="http://broker.echo.grid.local:8080",
        description="Echo broker API URL",
    )

    # Speaches URL (local to worker container)
    speaches_url: str = Field(
        default="http://localhost:8000",
        description="Speaches transcription service URL",
    )

    # DEPRECATED: Status is now available on main speaches port via /v1/downloads/status
    # This setting is ignored but kept for backwards compatibility
    speaches_status_url: str | None = Field(
        default=None,
        description="DEPRECATED: Status now available on main port",
    )

    # Temporary directory for processing
    temp_dir: Path = Field(
        default=Path("/tmp/echo-worker"),  # noqa: S108
        description="Temporary directory for audio files",
    )

    # Transcription settings
    whisper_model: str = Field(
        default="Systran/faster-whisper-small",
        description="Whisper model to use",
    )

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # Metrics
    metrics_port: int = Field(
        default=9090,
        description="Port for Prometheus metrics endpoint",
    )


# Global settings instance
_settings: Settings | None = None


def get_settings() -> Settings:
    """Get the global settings instance."""
    global _settings  # noqa: PLW0603
    if _settings is None:
        _settings = Settings()
    return _settings


def configure(settings: Settings) -> None:
    """Override global settings (useful for testing)."""
    global _settings  # noqa: PLW0603
    _settings = settings
