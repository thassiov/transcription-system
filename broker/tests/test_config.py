"""Tests for configuration module."""

import os
import subprocess
import sys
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
        settings = Settings(database_url="postgresql://user:pass@host:5432/db")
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

    def test_database_url_read_from_secrets_dir(self, tmp_path: Path) -> None:
        """A secrets file named after the setting supplies the database URL, so the
        password never has to be an environment variable."""
        url = "postgresql://echo:s3cret@postgres.grid.local:5432/echo"
        (tmp_path / "echo_database_url").write_text(url + "\n")

        settings = Settings(_secrets_dir=tmp_path)

        assert settings.database_url == url

    def test_environment_beats_secrets_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit environment variable overrides the secrets file."""
        (tmp_path / "echo_database_url").write_text("postgresql://from-file/echo")
        monkeypatch.setenv("ECHO_DATABASE_URL", "postgresql://from-env/echo")

        settings = Settings(_secrets_dir=tmp_path)

        assert settings.database_url == "postgresql://from-env/echo"

    def test_missing_secrets_dir_keeps_the_default(self, tmp_path: Path) -> None:
        """No secrets directory is not an error: the default URL applies."""
        settings = Settings(_secrets_dir=tmp_path / "does-not-exist")

        assert settings.database_url == Settings().database_url

    def test_default_settings_find_the_secrets_dir(self, tmp_path: Path) -> None:
        """Settings() with no arguments reads the directory named by ECHO_SECRETS_DIR
        (default /secrets). This is how the container gets its database password."""
        (tmp_path / "echo_database_url").write_text("postgresql://echo:s3cret@db/echo\n")
        env = {**os.environ, "ECHO_SECRETS_DIR": str(tmp_path)}
        env.pop("ECHO_DATABASE_URL", None)

        out = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-c",
                "from broker.config import Settings; print(Settings().database_url)",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

        assert out.stdout.strip() == "postgresql://echo:s3cret@db/echo"
        assert "does not exist" not in out.stderr
