"""Tests for progress reporting."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from worker.progress import PROGRESS_CHANNEL, ProgressReporter


@pytest.fixture
def mock_conn() -> AsyncMock:
    """Create a mock database connection."""
    conn = AsyncMock()
    conn.execute = AsyncMock()
    return conn


@pytest.fixture
def reporter(mock_conn: AsyncMock) -> ProgressReporter:
    """Create a progress reporter with mock connection."""
    return ProgressReporter(mock_conn, "test-job-123")


class TestProgressReporter:
    """Test ProgressReporter class."""

    def test_init(self, mock_conn: AsyncMock) -> None:
        """Test reporter initialization."""
        reporter = ProgressReporter(mock_conn, "job-123")
        assert reporter.job_id == "job-123"
        assert reporter.conn is mock_conn
        assert reporter._last_percent == -1


class TestReport:
    """Test report method."""

    @pytest.mark.asyncio
    async def test_report_sends_notify(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that report sends NOTIFY with correct payload."""
        await reporter.report("transcribing", 50, "Processing")

        # Check NOTIFY was called
        mock_conn.execute.assert_called_once()
        call_args = mock_conn.execute.call_args

        # Check SQL
        assert f"NOTIFY {PROGRESS_CHANNEL}" in call_args[0][0]

        # Check payload
        payload = json.loads(call_args[0][1])
        assert payload["job_id"] == "test-job-123"
        assert payload["stage"] == "transcribing"
        assert payload["percent"] == 50
        assert payload["message"] == "Processing"

    @pytest.mark.asyncio
    async def test_report_skips_duplicate_percent(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that duplicate percent values are skipped."""
        await reporter.report("transcribing", 50, "First")
        await reporter.report("transcribing", 50, "Second")

        # Should only be called once
        assert mock_conn.execute.call_count == 1

    @pytest.mark.asyncio
    async def test_report_allows_different_percent(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that different percent values are sent."""
        await reporter.report("transcribing", 50, "First")
        await reporter.report("transcribing", 60, "Second")

        assert mock_conn.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_report_allows_complete_even_if_same_percent(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that 'complete' stage is always sent."""
        await reporter.report("uploading", 100, "Uploading")
        await reporter.report("complete", 100, "Done")

        assert mock_conn.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_report_with_no_message(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test report with no message defaults to empty string."""
        await reporter.report("downloading", 10)

        call_args = mock_conn.execute.call_args
        payload = json.loads(call_args[0][1])
        assert payload["message"] == ""


class TestStageHelpers:
    """Test stage-specific helper methods."""

    @pytest.mark.asyncio
    async def test_downloading(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test downloading helper."""
        await reporter.downloading(50)

        call_args = mock_conn.execute.call_args
        payload = json.loads(call_args[0][1])
        assert payload["stage"] == "downloading"
        assert payload["percent"] == 50

    @pytest.mark.asyncio
    async def test_transcribing_scales_percent(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that transcribing maps 0-100% to 10-60%."""
        # At 0%
        await reporter.transcribing(0)
        payload = json.loads(mock_conn.execute.call_args[0][1])
        assert payload["percent"] == 10

        # At 100%
        mock_conn.execute.reset_mock()
        reporter._last_percent = -1  # Reset to allow new report
        await reporter.transcribing(100)
        payload = json.loads(mock_conn.execute.call_args[0][1])
        assert payload["percent"] == 60

    @pytest.mark.asyncio
    async def test_diarizing_scales_percent(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test that diarizing maps 0-100% to 60-90%."""
        # At 0%
        await reporter.diarizing(0)
        payload = json.loads(mock_conn.execute.call_args[0][1])
        assert payload["percent"] == 60

        # At 100%
        mock_conn.execute.reset_mock()
        reporter._last_percent = -1
        await reporter.diarizing(100)
        payload = json.loads(mock_conn.execute.call_args[0][1])
        assert payload["percent"] == 90

    @pytest.mark.asyncio
    async def test_uploading(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test uploading helper."""
        await reporter.uploading()

        call_args = mock_conn.execute.call_args
        payload = json.loads(call_args[0][1])
        assert payload["stage"] == "uploading"
        assert payload["percent"] == 95

    @pytest.mark.asyncio
    async def test_complete(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test complete helper."""
        await reporter.complete()

        call_args = mock_conn.execute.call_args
        payload = json.loads(call_args[0][1])
        assert payload["stage"] == "complete"
        assert payload["percent"] == 100

    @pytest.mark.asyncio
    async def test_failed(
        self, reporter: ProgressReporter, mock_conn: AsyncMock
    ) -> None:
        """Test failed helper."""
        await reporter.failed("Transcription error")

        call_args = mock_conn.execute.call_args
        payload = json.loads(call_args[0][1])
        assert payload["stage"] == "failed"
        assert payload["percent"] == 0
        assert payload["message"] == "Transcription error"
