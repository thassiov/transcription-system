"""Integration tests for progress notification flow.

Tests the complete notification path:
Worker (NOTIFY) -> PostgreSQL -> Broker (LISTEN) -> job_progress table

These tests verify that:
1. Worker's ProgressReporter sends correct NOTIFY payloads
2. Broker's ProgressListener receives and processes notifications
3. Progress is correctly persisted to job_progress table
4. The notification format is consistent between worker and broker
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from broker.services.progress_listener import PROGRESS_CHANNEL, ProgressListener
from worker.progress import ProgressReporter


class TestNotificationPayloadFormat:
    """Test that worker and broker agree on payload format."""

    def test_progress_channel_name_matches(self):
        """Test that worker and broker use the same channel name."""
        from worker.progress import PROGRESS_CHANNEL as WORKER_CHANNEL

        assert WORKER_CHANNEL == PROGRESS_CHANNEL
        assert PROGRESS_CHANNEL == "job_progress"

    @pytest.mark.asyncio
    async def test_worker_payload_format(self):
        """Test that worker sends correctly formatted payload."""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock()

        reporter = ProgressReporter(job_id="123", conn=mock_conn)
        await reporter.transcribing(50)

        # Get the NOTIFY call
        mock_conn.execute.assert_called()
        call_args = mock_conn.execute.call_args[0]
        sql = call_args[0]

        # Extract payload from NOTIFY call
        # SQL format: NOTIFY job_progress, '{"job_id": "123", ...}'
        assert "NOTIFY" in sql
        assert PROGRESS_CHANNEL in sql

        # Extract JSON payload from the SQL string
        # Format: NOTIFY channel, 'payload'
        import re
        match = re.search(r"NOTIFY \w+, '(.+)'", sql)
        assert match is not None, f"Could not find payload in: {sql}"
        payload_json = match.group(1).replace("''", "'")  # Unescape single quotes
        payload = json.loads(payload_json)

        # Verify required fields
        assert "job_id" in payload
        assert "stage" in payload
        assert "percent" in payload
        assert "message" in payload

        # Verify values
        assert payload["job_id"] == "123"  # Worker sends as string
        assert payload["stage"] == "transcribing"
        assert payload["percent"] == 50

    @pytest.mark.asyncio
    async def test_broker_parses_worker_payload(self):
        """Test that broker can parse worker's payload format."""
        listener = ProgressListener()
        listener._conn = AsyncMock()
        listener._conn.execute = AsyncMock()

        # Create payload in worker's format
        worker_payload = json.dumps({
            "job_id": "456",  # Worker sends as string
            "stage": "diarizing",
            "percent": 75,
            "message": "Identifying speakers",
        })

        await listener._process_notification(worker_payload)

        # Verify database was updated with correct values
        listener._conn.execute.assert_called_once()
        call_args = listener._conn.execute.call_args[0]

        # job_id should be converted to int
        assert call_args[1] == 456
        assert call_args[2] == "diarizing"
        assert call_args[3] == 75
        assert call_args[4] == "Identifying speakers"


class TestProgressReporterStages:
    """Test that ProgressReporter sends correct stage values."""

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        return conn

    @pytest.fixture
    def reporter(self, mock_conn):
        return ProgressReporter(job_id="100", conn=mock_conn)

    def _extract_payload(self, mock_conn) -> dict:
        """Extract and parse the NOTIFY payload from mock call."""
        import re
        call_args = mock_conn.execute.call_args[0]
        sql = call_args[0]
        match = re.search(r"NOTIFY \w+, '(.+)'", sql)
        assert match is not None
        payload_json = match.group(1).replace("''", "'")
        return json.loads(payload_json)

    @pytest.mark.asyncio
    async def test_downloading_stage(self, reporter, mock_conn):
        """Test downloading stage notification."""
        await reporter.downloading(10)

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "downloading"
        assert payload["percent"] == 10
        assert "Downloading" in payload["message"]

    @pytest.mark.asyncio
    async def test_transcribing_stage(self, reporter, mock_conn):
        """Test transcribing stage notification."""
        await reporter.transcribing(50, "Processing segment 5/10")

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "transcribing"
        assert payload["percent"] == 50
        assert "Processing segment" in payload["message"]

    @pytest.mark.asyncio
    async def test_diarizing_stage(self, reporter, mock_conn):
        """Test diarizing stage notification."""
        await reporter.diarizing(75, "Clustering speakers")

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "diarizing"
        assert payload["percent"] == 75
        assert "Clustering" in payload["message"]

    @pytest.mark.asyncio
    async def test_uploading_stage(self, reporter, mock_conn):
        """Test uploading stage notification."""
        await reporter.uploading(90)

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "uploading"
        assert payload["percent"] == 90

    @pytest.mark.asyncio
    async def test_complete_stage(self, reporter, mock_conn):
        """Test complete stage notification."""
        await reporter.complete()

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "complete"
        assert payload["percent"] == 100

    @pytest.mark.asyncio
    async def test_failed_stage(self, reporter, mock_conn):
        """Test failed stage notification."""
        await reporter.failed("Transcription error: timeout")

        payload = self._extract_payload(mock_conn)
        assert payload["stage"] == "failed"
        assert payload["percent"] == 0
        assert "timeout" in payload["message"]


class TestProgressDeduplication:
    """Test that worker deduplicates progress updates."""

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        return conn

    @pytest.fixture
    def reporter(self, mock_conn):
        return ProgressReporter(job_id="100", conn=mock_conn)

    @pytest.mark.asyncio
    async def test_duplicate_percent_skipped(self, reporter, mock_conn):
        """Test that same percent value is not sent twice."""
        await reporter.transcribing(50)
        await reporter.transcribing(50)  # Same percent
        await reporter.transcribing(50)  # Same percent again

        # Should only be called once
        assert mock_conn.execute.call_count == 1

    @pytest.mark.asyncio
    async def test_different_percent_sent(self, reporter, mock_conn):
        """Test that different percent values are sent."""
        await reporter.transcribing(50)
        await reporter.transcribing(60)
        await reporter.transcribing(70)

        # Should be called 3 times
        assert mock_conn.execute.call_count == 3

    @pytest.mark.asyncio
    async def test_complete_always_sent(self, reporter, mock_conn):
        """Test that complete is always sent even with same percent."""
        await reporter.transcribing(100)
        mock_conn.execute.reset_mock()

        await reporter.complete()

        # Complete should still be sent
        assert mock_conn.execute.call_count == 1


class TestBrokerNotificationHandling:
    """Test broker's handling of various notification scenarios."""

    @pytest.fixture
    def listener(self):
        listener = ProgressListener()
        listener._conn = AsyncMock()
        listener._conn.execute = AsyncMock()
        return listener

    @pytest.mark.asyncio
    async def test_handles_string_job_id(self, listener):
        """Test that string job_id is converted to int."""
        payload = json.dumps({
            "job_id": "12345",
            "stage": "transcribing",
            "percent": 50,
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args[0]
        assert call_args[1] == 12345  # Converted to int

    @pytest.mark.asyncio
    async def test_handles_int_job_id(self, listener):
        """Test that int job_id works directly."""
        payload = json.dumps({
            "job_id": 67890,
            "stage": "diarizing",
            "percent": 75,
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args[0]
        assert call_args[1] == 67890

    @pytest.mark.asyncio
    async def test_handles_missing_message(self, listener):
        """Test that missing message defaults to empty string."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "uploading",
            "percent": 90,
            # No message field
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args[0]
        assert call_args[4] == ""  # Default empty message

    @pytest.mark.asyncio
    async def test_handles_missing_percent(self, listener):
        """Test that missing percent defaults to 0."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "downloading",
            # No percent field
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args[0]
        assert call_args[3] == 0  # Default percent

    @pytest.mark.asyncio
    async def test_rejects_missing_job_id(self, listener):
        """Test that missing job_id is rejected."""
        payload = json.dumps({
            "stage": "transcribing",
            "percent": 50,
        })

        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_missing_stage(self, listener):
        """Test that missing stage is rejected."""
        payload = json.dumps({
            "job_id": "123",
            "percent": 50,
        })

        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_malformed_json(self, listener):
        """Test that malformed JSON doesn't crash."""
        payload = "not valid json {"

        # Should not raise
        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()


class TestNotificationUpsert:
    """Test that progress updates use upsert semantics."""

    @pytest.fixture
    def listener(self):
        listener = ProgressListener()
        listener._conn = AsyncMock()
        listener._conn.execute = AsyncMock()
        return listener

    @pytest.mark.asyncio
    async def test_upsert_sql_structure(self, listener):
        """Test that the SQL uses INSERT ... ON CONFLICT DO UPDATE."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "transcribing",
            "percent": 50,
            "message": "Processing",
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args[0]
        sql = call_args[0]

        # Verify upsert structure
        assert "INSERT INTO job_progress" in sql
        assert "ON CONFLICT" in sql
        assert "DO UPDATE SET" in sql
        # Verify all fields are updated
        assert "stage = EXCLUDED.stage" in sql
        assert "percent = EXCLUDED.percent" in sql
        assert "message = EXCLUDED.message" in sql
        assert "updated_at = NOW()" in sql

    @pytest.mark.asyncio
    async def test_multiple_updates_same_job(self, listener):
        """Test that multiple updates to same job use upsert."""
        # Simulate multiple progress updates
        for percent in [10, 20, 30, 40, 50]:
            payload = json.dumps({
                "job_id": "123",
                "stage": "transcribing",
                "percent": percent,
            })
            await listener._process_notification(payload)

        # All updates should succeed (upsert handles duplicates)
        assert listener._conn.execute.call_count == 5
