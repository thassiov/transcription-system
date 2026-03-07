"""Tests for job state transitions.

Verifies that jobs follow valid state machine transitions and that
invalid transitions are rejected.

Job States (from PGQueuer):
- queued: Waiting in queue
- picked: Worker has claimed it
- successful: Completed successfully
- exception: Failed after retries
- canceled: User cancelled

Valid Transitions:
- queued -> picked (worker claims job)
- queued -> canceled (user cancels before processing)
- picked -> successful (job completes)
- picked -> exception (job fails)
- picked -> canceled (user cancels during processing)

Invalid Transitions:
- successful -> any (terminal state)
- exception -> any (terminal state)
- canceled -> any (terminal state)
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from broker.models import JobStage, JobStatus
from broker.services.job_service import JobNotFoundError, JobService


class TestCancelTransitions:
    """Test job cancellation state transitions."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.fetchrow = AsyncMock()
        conn.execute = AsyncMock()
        return conn

    @pytest.mark.asyncio
    async def test_cancel_from_queued(self, service, mock_conn):
        """Test: queued -> canceled is valid."""
        mock_conn.fetchrow.return_value = {"status": "queued"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            result = await service.cancel_job(123)

        assert result == JobStatus.CANCELED

        # Verify pgqueuer status was updated
        update_calls = [c for c in mock_conn.execute.call_args_list
                       if "UPDATE pgqueuer" in c[0][0]]
        assert len(update_calls) == 1
        assert "canceled" in str(update_calls[0])

    @pytest.mark.asyncio
    async def test_cancel_from_picked(self, service, mock_conn):
        """Test: picked -> canceled is valid."""
        mock_conn.fetchrow.return_value = {"status": "picked"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            result = await service.cancel_job(123)

        assert result == JobStatus.CANCELED

    @pytest.mark.asyncio
    async def test_cancel_from_successful_rejected(self, service, mock_conn):
        """Test: successful -> canceled is rejected (terminal state)."""
        mock_conn.fetchrow.return_value = {"status": "successful"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(ValueError, match="Cannot cancel"):
                await service.cancel_job(123)

    @pytest.mark.asyncio
    async def test_cancel_from_exception_rejected(self, service, mock_conn):
        """Test: exception -> canceled is rejected (terminal state)."""
        mock_conn.fetchrow.return_value = {"status": "exception"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(ValueError, match="Cannot cancel"):
                await service.cancel_job(123)

    @pytest.mark.asyncio
    async def test_cancel_from_canceled_rejected(self, service, mock_conn):
        """Test: canceled -> canceled is rejected (already terminal)."""
        mock_conn.fetchrow.return_value = {"status": "canceled"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(ValueError, match="Cannot cancel"):
                await service.cancel_job(123)

    @pytest.mark.asyncio
    async def test_cancel_updates_progress_to_failed(self, service, mock_conn):
        """Test that cancellation updates progress stage to failed."""
        mock_conn.fetchrow.return_value = {"status": "queued"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.cancel_job(123)

        # Verify job_progress was updated
        progress_calls = [c for c in mock_conn.execute.call_args_list
                         if "UPDATE job_progress" in c[0][0]]
        assert len(progress_calls) == 1
        # Check stage is set to failed
        assert JobStage.FAILED.value in str(progress_calls[0])


class TestCompletionTransitions:
    """Test job completion state transitions."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        conn.fetchval = AsyncMock(return_value="file-uuid")
        return conn

    @pytest.mark.asyncio
    async def test_mark_completed_updates_metadata(self, service, mock_conn):
        """Test that mark_completed updates job_metadata with completion info."""
        result = {
            "language": "en",
            "speakers": ["SPEAKER_00"],
            "word_count": 100,
            "segments": [{"text": "test"}],
            "duration": 30.0,
        }

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_completed(123, result, 5.5)

        # Verify metadata update includes completion timestamp
        metadata_calls = [c for c in mock_conn.execute.call_args_list
                         if "UPDATE job_metadata" in c[0][0]]
        assert len(metadata_calls) == 1
        assert "completed_at" in metadata_calls[0][0][0]
        assert "processing_time_seconds" in metadata_calls[0][0][0]

    @pytest.mark.asyncio
    async def test_mark_completed_stores_result(self, service, mock_conn):
        """Test that mark_completed stores result in job_results table."""
        result = {
            "language": "en",
            "speakers": [],
            "word_count": 50,
            "segments": [],
            "duration": 10.0,
        }

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_completed(123, result, 2.0)

        # Verify results insert
        results_calls = [c for c in mock_conn.execute.call_args_list
                        if "INSERT INTO job_results" in c[0][0]]
        assert len(results_calls) == 1

    @pytest.mark.asyncio
    async def test_mark_completed_sets_progress_complete(self, service, mock_conn):
        """Test that mark_completed sets progress stage to complete."""
        result = {"language": "en", "speakers": [], "word_count": 0, "segments": []}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_completed(123, result, 1.0)

        # Verify progress is set to complete with 100%
        progress_calls = [c for c in mock_conn.execute.call_args_list
                         if "UPDATE job_progress" in c[0][0]]
        assert len(progress_calls) == 1
        call_sql = progress_calls[0][0][0]
        assert "stage" in call_sql
        # Verify 100% is in the SQL (hardcoded in the query)
        assert "percent = 100" in call_sql
        # Verify stage is complete
        assert JobStage.COMPLETE.value in str(progress_calls[0])


class TestFailureTransitions:
    """Test job failure state transitions."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        return conn

    @pytest.mark.asyncio
    async def test_mark_failed_stores_error(self, service, mock_conn):
        """Test that mark_failed stores error message."""
        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_failed(123, "Transcription failed: timeout")

        # Verify error stored in metadata
        metadata_calls = [c for c in mock_conn.execute.call_args_list
                         if "UPDATE job_metadata" in c[0][0]]
        assert len(metadata_calls) == 1
        assert "error_message" in metadata_calls[0][0][0]

    @pytest.mark.asyncio
    async def test_mark_failed_sets_progress_failed(self, service, mock_conn):
        """Test that mark_failed sets progress stage to failed."""
        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_failed(123, "Error occurred")

        # Verify progress is set to failed
        progress_calls = [c for c in mock_conn.execute.call_args_list
                         if "UPDATE job_progress" in c[0][0]]
        assert len(progress_calls) == 1
        assert JobStage.FAILED.value in str(progress_calls[0])


class TestProgressStageTransitions:
    """Test progress stage transitions."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.mark.asyncio
    async def test_update_progress_upserts(self, service):
        """Test that update_progress uses upsert."""
        with patch("broker.database.execute") as mock_execute:
            await service.update_progress(123, JobStage.TRANSCRIBING, 50, "Processing")

            mock_execute.assert_called_once()
            sql = mock_execute.call_args[0][0]
            assert "INSERT INTO job_progress" in sql
            assert "ON CONFLICT" in sql
            assert "DO UPDATE" in sql

    @pytest.mark.asyncio
    async def test_update_progress_valid_stages(self, service):
        """Test updating to various valid stages."""
        stages = [
            (JobStage.QUEUED, 0, "Waiting"),
            (JobStage.DOWNLOADING, 10, "Downloading file"),
            (JobStage.TRANSCRIBING, 50, "Transcribing"),
            (JobStage.DIARIZING, 75, "Identifying speakers"),
            (JobStage.UPLOADING, 90, "Uploading results"),
            (JobStage.COMPLETE, 100, "Done"),
        ]

        for stage, percent, message in stages:
            with patch("broker.database.execute") as mock_execute:
                await service.update_progress(123, stage, percent, message)

                # Verify stage value was passed
                call_args = mock_execute.call_args[0]
                assert stage.value in call_args


class TestJobStateQueries:
    """Test querying job state."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.mark.asyncio
    async def test_get_job_queries_both_queue_and_log(self, service):
        """Test that get_job checks both pgqueuer and pgqueuer_log."""
        mock_row = {
            "job_id": 123,
            "file_id": uuid4(),
            "status": "successful",
            "created_at": datetime.now(UTC),
            "original_name": "test.wav",
            "duration_seconds": 60.0,
            "language": "en",
            "diarize": True,
            "priority": 0,
            "output_formats": ["json"],
            "started_at": datetime.now(UTC),
            "completed_at": datetime.now(UTC),
            "processing_time_seconds": 5.0,
            "error_message": None,
            "result_json": None,
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row) as mock_fetch:
            await service.get_job(123)

            # Verify the query uses UNION to check both tables
            sql = mock_fetch.call_args[0][0]
            assert "pgqueuer" in sql
            assert "pgqueuer_log" in sql
            assert "UNION" in sql

    @pytest.mark.asyncio
    async def test_get_progress_returns_current_state(self, service):
        """Test that get_progress returns current progress state."""
        mock_row = {
            "job_id": 123,
            "stage": "transcribing",
            "percent": 50,
            "message": "Processing audio",
            "updated_at": datetime.now(UTC),
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            progress = await service.get_progress(123)

        assert progress.stage == JobStage.TRANSCRIBING
        assert progress.percent == 50
        assert progress.message == "Processing audio"

    @pytest.mark.asyncio
    async def test_get_progress_not_found(self, service):
        """Test that get_progress raises for missing job."""
        with patch("broker.services.job_service.fetch_one", return_value=None):
            with pytest.raises(JobNotFoundError):
                await service.get_progress(999)
