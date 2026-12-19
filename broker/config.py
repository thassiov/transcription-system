"""Broker configuration using pydantic-settings."""

import os
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _secrets_dir() -> str | None:
    """Directory that holds secret settings, one file per setting, or None if absent.

    A file named like the environment variable in lower case, for example
    ``echo_database_url``, supplies that setting. The container mounts ``/secrets``;
    ECHO_SECRETS_DIR points somewhere else. An absent directory is not an error.
    """
    path = os.environ.get("ECHO_SECRETS_DIR", "/secrets")
    return path if Path(path).is_dir() else None


class Settings(BaseSettings):
    """Broker configuration.

    All settings can be overridden via environment variables with ECHO_ prefix.
    Example: ECHO_DATABASE_URL=postgresql://...

    Secrets such as the database URL can instead be files in the secrets directory
    (see ``_secrets_dir``). An environment variable wins over a file.
    """

    model_config = SettingsConfigDict(
        env_prefix="ECHO_",
        env_file=".env",
        env_file_encoding="utf-8",
        secrets_dir=_secrets_dir(),
        case_sensitive=False,
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 8080
    debug: bool = False

    # Database
    database_url: str = Field(
        default="postgresql://echo:echo@postgres.grid.local:5432/echo",
        description="PostgreSQL connection URL",
    )
    database_pool_min: int = Field(default=2, ge=1)
    database_pool_max: int = Field(default=10, ge=1)
    database_connect_wait_seconds: int = Field(
        default=300,
        ge=0,
        description=(
            "How long the broker keeps retrying at startup when the database is not accepting connections yet "
            "(for example while Postgres recovers after a power cut). 0 means try once and fail."
        ),
    )

    # Storage
    storage_dir: Path = Field(
        default=Path("/storage/files"),
        description="Base directory for file storage",
    )
    max_upload_size_mb: int = Field(default=10240, description="Max upload size in MB (10GB)")
    storage_quota_gb: int = Field(default=100, description="Storage quota in GB")

    # Audio extraction
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    audio_format: Literal["wav", "flac"] = "wav"
    audio_sample_rate: int = 16000
    audio_channels: int = 1

    # Job queue
    job_queue_name: str = "transcribe"
    job_default_priority: int = 0

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # Metrics
    metrics_enabled: bool = True

    @field_validator("storage_dir", mode="before")
    @classmethod
    def parse_storage_dir(cls, v: str | Path) -> Path:
        """Convert string to Path."""
        return Path(v) if isinstance(v, str) else v

    @property
    def max_upload_size_bytes(self) -> int:
        """Max upload size in bytes."""
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def storage_quota_bytes(self) -> int:
        """Storage quota in bytes."""
        return self.storage_quota_gb * 1024 * 1024 * 1024


# Global settings instance - lazy loaded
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
