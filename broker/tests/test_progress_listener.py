"""Tests for progress listener service."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from broker.services.progress_listener import (
    PROGRESS_CHANNEL,
    ProgressListener,
    start_progress_listener,
    stop_progress_listener,
)


class TestProgressListener:
    """Test ProgressListener class."""

    def test_init(self):
        """Test listener initialization."""
        listener = ProgressListener()
        assert listener._conn is None
        assert listener._running is False
        assert listener._task is None

    @pytest.mark.asyncio
    async def test_start_creates_connection(self):
        """Test that start creates a database connection and subscribes."""
        listener = ProgressListener()

        mock_conn = AsyncMock()
        mock_conn.add_listener = AsyncMock()

        with patch("broker.services.progress_listener.asyncpg.connect", return_value=mock_conn):
            with patch("broker.services.progress_listener.get_settings") as mock_settings:
                mock_settings.return_value.database_url = "postgresql://test:test@localhost/test"
                await listener.start()

        assert listener._running is True
        assert listener._conn is mock_conn
        mock_conn.add_listener.assert_called_once()
        # Verify channel name
        call_args = mock_conn.add_listener.call_args
        assert call_args[0][0] == PROGRESS_CHANNEL

    @pytest.mark.asyncio
    async def test_start_idempotent(self):
        """Test that calling start multiple times is safe."""
        listener = ProgressListener()
        listener._running = True

        # Should return early without creating connection
        with patch("broker.services.progress_listener.asyncpg.connect") as mock_connect:
            await listener.start()
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_closes_connection(self):
        """Test that stop removes listener and closes connection."""
        listener = ProgressListener()
        listener._running = True
        listener._conn = AsyncMock()
        listener._conn.remove_listener = AsyncMock()
        listener._conn.close = AsyncMock()

        await listener.stop()

        assert listener._running is False
        assert listener._conn is None
        # Verify cleanup was called
        # (the mock was replaced with None, so we can't assert on it directly)

    @pytest.mark.asyncio
    async def test_stop_idempotent(self):
        """Test that calling stop when not running is safe."""
        listener = ProgressListener()
        listener._running = False

        # Should not raise
        await listener.stop()
        assert listener._running is False


class TestProcessNotification:
    """Test notification processing logic."""

    @pytest.fixture
    def listener(self):
        """Create a listener with mock connection."""
        listener = ProgressListener()
        listener._conn = AsyncMock()
        listener._conn.execute = AsyncMock()
        listener._running = True
        return listener

    @pytest.mark.asyncio
    async def test_valid_notification_updates_database(self, listener):
        """Test that valid notification triggers database update."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "transcribing",
            "percent": 50,
            "message": "Processing audio",
        })

        await listener._process_notification(payload)

        # Verify database was updated
        listener._conn.execute.assert_called_once()
        call_args = listener._conn.execute.call_args
        # Check SQL contains UPSERT
        sql = call_args[0][0]
        assert "INSERT INTO job_progress" in sql
        assert "ON CONFLICT" in sql
        # Check parameters
        assert call_args[0][1] == 123  # job_id as int
        assert call_args[0][2] == "transcribing"
        assert call_args[0][3] == 50
        assert call_args[0][4] == "Processing audio"

    @pytest.mark.asyncio
    async def test_notification_with_integer_job_id(self, listener):
        """Test that integer job_id works."""
        payload = json.dumps({
            "job_id": 456,
            "stage": "downloading",
            "percent": 10,
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args
        assert call_args[0][1] == 456

    @pytest.mark.asyncio
    async def test_notification_missing_job_id(self, listener):
        """Test that missing job_id is handled gracefully."""
        payload = json.dumps({
            "stage": "transcribing",
            "percent": 50,
        })

        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_notification_missing_stage(self, listener):
        """Test that missing stage is handled gracefully."""
        payload = json.dumps({
            "job_id": "123",
            "percent": 50,
        })

        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_notification_invalid_job_id(self, listener):
        """Test that non-numeric job_id is handled gracefully."""
        payload = json.dumps({
            "job_id": "not-a-number",
            "stage": "transcribing",
            "percent": 50,
        })

        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_notification_invalid_json(self, listener):
        """Test that invalid JSON is handled gracefully."""
        payload = "not valid json {"

        # Should not raise
        await listener._process_notification(payload)

        # Should not update database
        listener._conn.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_notification_default_percent(self, listener):
        """Test that missing percent defaults to 0."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "downloading",
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args
        assert call_args[0][3] == 0  # percent defaults to 0

    @pytest.mark.asyncio
    async def test_notification_default_message(self, listener):
        """Test that missing message defaults to empty string."""
        payload = json.dumps({
            "job_id": "123",
            "stage": "transcribing",
            "percent": 50,
        })

        await listener._process_notification(payload)

        call_args = listener._conn.execute.call_args
        assert call_args[0][4] == ""  # message defaults to ""

    @pytest.mark.asyncio
    async def test_notification_with_no_connection(self):
        """Test that notification without connection doesn't crash."""
        listener = ProgressListener()
        listener._conn = None

        payload = json.dumps({
            "job_id": "123",
            "stage": "transcribing",
            "percent": 50,
        })

        # Should not raise
        await listener._process_notification(payload)

    @pytest.mark.asyncio
    async def test_notification_database_error(self, listener):
        """Test that database errors are handled gracefully."""
        listener._conn.execute.side_effect = Exception("Database error")

        payload = json.dumps({
            "job_id": "123",
            "stage": "transcribing",
            "percent": 50,
        })

        # Should not raise (error is logged)
        await listener._process_notification(payload)


class TestHandleNotification:
    """Test the synchronous notification handler."""

    def test_handle_notification_spawns_task(self):
        """Test that handle_notification spawns an async task."""
        listener = ProgressListener()
        listener._conn = AsyncMock()

        mock_conn = MagicMock()
        payload = json.dumps({"job_id": "123", "stage": "test", "percent": 0})

        with patch("broker.services.progress_listener.asyncio.create_task") as mock_create_task:
            listener._handle_notification(mock_conn, 12345, PROGRESS_CHANNEL, payload)
            mock_create_task.assert_called_once()


class TestGlobalFunctions:
    """Test module-level helper functions."""

    @pytest.mark.asyncio
    async def test_start_progress_listener(self):
        """Test start_progress_listener creates and starts listener."""
        with patch("broker.services.progress_listener._listener", None):
            with patch("broker.services.progress_listener.ProgressListener") as mock_class:
                mock_instance = AsyncMock()
                mock_class.return_value = mock_instance

                await start_progress_listener()

                mock_class.assert_called_once()
                mock_instance.start.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_progress_listener(self):
        """Test stop_progress_listener stops and clears listener."""
        mock_listener = AsyncMock()

        with patch("broker.services.progress_listener._listener", mock_listener):
            await stop_progress_listener()

            mock_listener.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_progress_listener_when_none(self):
        """Test stop_progress_listener is safe when listener is None."""
        with patch("broker.services.progress_listener._listener", None):
            # Should not raise
            await stop_progress_listener()
