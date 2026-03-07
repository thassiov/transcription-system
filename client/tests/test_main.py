"""Tests for client main module and CLI."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from client.broker_client import BrokerError
from client.config import Settings, configure
from client.extractor import ExtractionError
from client.main import (
    Mode,
    async_main,
    check_and_download_results,
    parse_args,
    process_file,
    run_submit_only,
    run_sync,
)
from client.registry import FileStatus, Registry


@pytest.fixture
def mock_settings(tmp_path: Path) -> Settings:
    """Configure settings for tests."""
    settings = Settings(
        broker_url="http://test-broker:8080",
        data_dir=tmp_path / "data",
        registry_dir=tmp_path / "registry",
        poll_interval=1,
    )
    configure(settings)
    (tmp_path / "data").mkdir()
    (tmp_path / "registry").mkdir()
    return settings


@pytest.fixture
def registry(mock_settings: Settings) -> Registry:
    """Create a registry."""
    return Registry()


@pytest.fixture
def mock_broker() -> AsyncMock:
    """Create mock broker client."""
    broker = AsyncMock()
    broker.health_check = AsyncMock(return_value=True)
    broker.upload = AsyncMock(
        return_value=MagicMock(job_id=123, file_id="file-uuid-123")
    )
    broker.get_jobs_batch = AsyncMock(return_value={})
    broker.download_result = AsyncMock()
    broker.__aenter__ = AsyncMock(return_value=broker)
    broker.__aexit__ = AsyncMock(return_value=None)
    return broker


class TestMode:
    """Test Mode enum."""

    def test_mode_values(self) -> None:
        """Test mode string values."""
        assert Mode.SUBMIT_ONLY.value == "submit-only"
        assert Mode.SYNC.value == "sync"
        assert Mode.WATCH.value == "watch"


class TestParseArgs:
    """Test CLI argument parsing."""

    def test_default_mode_is_sync(self) -> None:
        """Test default mode is sync."""
        with patch("sys.argv", ["echo-client"]):
            args = parse_args()
            assert args.sync is True
            assert args.submit_only is False
            assert args.watch is False

    def test_submit_only_mode(self) -> None:
        """Test submit-only mode."""
        with patch("sys.argv", ["echo-client", "--submit-only"]):
            args = parse_args()
            assert args.submit_only is True

    def test_watch_mode(self) -> None:
        """Test watch mode."""
        with patch("sys.argv", ["echo-client", "--watch"]):
            args = parse_args()
            assert args.watch is True

    def test_broker_url_override(self) -> None:
        """Test broker URL override."""
        with patch("sys.argv", ["echo-client", "--broker-url", "http://custom:9000"]):
            args = parse_args()
            assert args.broker_url == "http://custom:9000"

    def test_data_dir_override(self) -> None:
        """Test data dir override."""
        with patch("sys.argv", ["echo-client", "--data-dir", "/custom/data"]):
            args = parse_args()
            assert args.data_dir == Path("/custom/data")

    def test_log_level_override(self) -> None:
        """Test log level override."""
        with patch("sys.argv", ["echo-client", "--log-level", "DEBUG"]):
            args = parse_args()
            assert args.log_level == "DEBUG"

    def test_json_logs_flag(self) -> None:
        """Test JSON logs flag."""
        with patch("sys.argv", ["echo-client", "--json-logs"]):
            args = parse_args()
            assert args.json_logs is True


class TestProcessFile:
    """Test process_file function."""

    @pytest.mark.asyncio
    async def test_successful_processing(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
        tmp_path: Path,
    ) -> None:
        """Test successful file processing."""
        # Create test file
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test video content")
        registry.add(test_file)

        # Mock extractor
        with patch("client.main.extract_audio") as mock_extract:
            mock_extract.return_value = MagicMock(
                path=tmp_path / "audio.wav",
                duration=60.0,
                size_bytes=1024,
            )

            with patch("client.main.cleanup_audio"):
                result = await process_file(test_file, registry, mock_broker)

        assert result is True

        # Check registry was updated
        record = registry.get_by_path(test_file)
        assert record is not None
        assert record.status == FileStatus.PROCESSING
        assert record.job_id == 123
        assert record.file_id == "file-uuid-123"

    @pytest.mark.asyncio
    async def test_extraction_failure(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test handling extraction failure."""
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test")
        registry.add(test_file)

        with patch("client.main.extract_audio") as mock_extract:
            mock_extract.side_effect = ExtractionError("ffmpeg failed")

            result = await process_file(test_file, registry, mock_broker)

        assert result is False

        record = registry.get_by_path(test_file)
        assert record is not None
        assert record.status == FileStatus.FAILED
        assert "Extraction failed" in (record.error or "")

    @pytest.mark.asyncio
    async def test_upload_failure(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
        tmp_path: Path,
    ) -> None:
        """Test handling upload failure."""
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test")
        registry.add(test_file)

        mock_broker.upload.side_effect = BrokerError("Connection refused")

        with patch("client.main.extract_audio") as mock_extract:
            mock_extract.return_value = MagicMock(
                path=tmp_path / "audio.wav",
                duration=60.0,
                size_bytes=1024,
            )

            with patch("client.main.cleanup_audio"):
                result = await process_file(test_file, registry, mock_broker)

        assert result is False

        record = registry.get_by_path(test_file)
        assert record is not None
        assert record.status == FileStatus.FAILED


class TestCheckAndDownloadResults:
    """Test check_and_download_results function."""

    @pytest.mark.asyncio
    async def test_no_processing_jobs(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test with no jobs in processing state."""
        completed, failed = await check_and_download_results(registry, mock_broker)

        assert completed == 0
        assert failed == 0
        mock_broker.get_jobs_batch.assert_not_called()

    @pytest.mark.asyncio
    async def test_downloads_completed_job(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test downloading results for completed job."""
        # Add a processing file
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test")
        registry.add(test_file)
        registry.update_job(test_file, 123, "file-uuid-123", "http://broker")

        # Mock batch status response
        mock_broker.get_jobs_batch.return_value = {
            123: MagicMock(status="successful", file_id="file-uuid-123"),
        }

        # Mock download result
        mock_broker.download_result.return_value = MagicMock(
            job_id=123,
            file_id="file-uuid-123",
            files={"json": "{}", "srt": "1\n..."},
            metadata={},
            language="en",
            speakers=[],
            word_count=100,
            segment_count=10,
        )

        with patch("client.main.organize_output") as mock_organize:
            mock_organize.return_value = mock_settings.data_dir / "video"

            completed, failed = await check_and_download_results(registry, mock_broker)

        assert completed == 1
        assert failed == 0

        record = registry.get_by_path(test_file)
        assert record is not None
        assert record.status == FileStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_handles_failed_job(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test handling failed job from broker."""
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test")
        registry.add(test_file)
        registry.update_job(test_file, 123, "file-uuid-123", "http://broker")

        mock_broker.get_jobs_batch.return_value = {
            123: MagicMock(status="exception", error="Processing error"),
        }

        completed, failed = await check_and_download_results(registry, mock_broker)

        assert completed == 0
        assert failed == 1

        record = registry.get_by_path(test_file)
        assert record is not None
        assert record.status == FileStatus.FAILED


class TestRunSubmitOnly:
    """Test run_submit_only function."""

    @pytest.mark.asyncio
    async def test_no_files_to_process(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test with no files to process."""
        exit_code = await run_submit_only(registry, mock_broker)
        assert exit_code == 0

    @pytest.mark.asyncio
    async def test_processes_files(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
        tmp_path: Path,
    ) -> None:
        """Test processing files."""
        # Create test files
        test_file = mock_settings.data_dir / "video.mp4"
        test_file.write_bytes(b"test")

        with patch("client.main.extract_audio") as mock_extract:
            mock_extract.return_value = MagicMock(
                path=tmp_path / "audio.wav",
                duration=60.0,
                size_bytes=1024,
            )

            with patch("client.main.cleanup_audio"):
                exit_code = await run_submit_only(registry, mock_broker)

        assert exit_code == 0
        mock_broker.upload.assert_called_once()


class TestRunSync:
    """Test run_sync function."""

    @pytest.mark.asyncio
    async def test_completes_when_no_processing(
        self,
        mock_settings: Settings,
        registry: Registry,
        mock_broker: AsyncMock,
    ) -> None:
        """Test sync completes when no jobs processing."""
        # Patch poll interval to avoid long waits
        mock_settings.poll_interval = 0

        exit_code = await run_sync(registry, mock_broker)
        assert exit_code == 0


class TestAsyncMain:
    """Test async_main function."""

    @pytest.mark.asyncio
    async def test_broker_unreachable(self, mock_settings: Settings) -> None:
        """Test handling when broker is unreachable."""
        with patch("client.main.BrokerClient") as mock_client_class:
            mock_broker = AsyncMock()
            mock_broker.health_check = AsyncMock(return_value=False)
            mock_broker.__aenter__ = AsyncMock(return_value=mock_broker)
            mock_broker.__aexit__ = AsyncMock(return_value=None)
            mock_client_class.return_value = mock_broker

            exit_code = await async_main(Mode.SUBMIT_ONLY)

        assert exit_code == 1

    @pytest.mark.asyncio
    async def test_submit_only_mode(self, mock_settings: Settings) -> None:
        """Test submit-only mode execution."""
        with patch("client.main.BrokerClient") as mock_client_class:
            mock_broker = AsyncMock()
            mock_broker.health_check = AsyncMock(return_value=True)
            mock_broker.__aenter__ = AsyncMock(return_value=mock_broker)
            mock_broker.__aexit__ = AsyncMock(return_value=None)
            mock_client_class.return_value = mock_broker

            with patch("client.main.run_submit_only") as mock_run:
                mock_run.return_value = 0

                exit_code = await async_main(Mode.SUBMIT_ONLY)

        assert exit_code == 0
        mock_run.assert_called_once()

    @pytest.mark.asyncio
    async def test_sync_mode(self, mock_settings: Settings) -> None:
        """Test sync mode execution."""
        with patch("client.main.BrokerClient") as mock_client_class:
            mock_broker = AsyncMock()
            mock_broker.health_check = AsyncMock(return_value=True)
            mock_broker.__aenter__ = AsyncMock(return_value=mock_broker)
            mock_broker.__aexit__ = AsyncMock(return_value=None)
            mock_client_class.return_value = mock_broker

            with patch("client.main.run_sync") as mock_run:
                mock_run.return_value = 0

                exit_code = await async_main(Mode.SYNC)

        assert exit_code == 0
        mock_run.assert_called_once()
