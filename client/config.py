"""Client configuration using pydantic-settings."""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Remote client configuration.

    All settings can be overridden via environment variables with ECHO_CLIENT_ prefix.
    """

    model_config = SettingsConfigDict(
        env_prefix="ECHO_CLIENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Broker connection
    broker_url: str = Field(
        default="http://broker.echo.grid.local:8080",
        description="Echo broker API URL",
    )
    broker_timeout: int = Field(
        default=300,
        description="HTTP timeout in seconds",
    )

    # Directories
    data_dir: Path = Field(
        default=Path("/data"),
        description="Directory to scan for files",
    )
    registry_dir: Path = Field(
        default=Path("/registry"),
        description="Directory for registry database",
    )

    # Processing
    poll_interval: int = Field(
        default=30,
        description="Seconds between status checks",
    )
    concurrent_uploads: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Max parallel uploads",
    )

    # Audio extraction
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    audio_format: Literal["wav", "flac"] = "wav"
    audio_sample_rate: int = 16000
    audio_channels: int = 1

    # Output
    move_original: bool = Field(
        default=True,
        description="Move original file into output directory",
    )
    output_formats: list[str] = Field(
        default=["json", "srt", "txt"],
        description="Output formats to download",
    )

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @property
    def registry_db_path(self) -> Path:
        """Path to the SQLite registry database."""
        return self.registry_dir / "registry.db"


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
