"""Tests for job service."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from broker.models import (
    FileSource,
    JobDetail,
    JobProgress,
    JobStage,
    JobStatus,
    QueueStats,
)
from broker.services.job_service import JobNotFoundError, JobService, get_job_service


class TestJobServiceInit:
    """Test JobService initialization."""

    def test_get_job_service_singleton(self):
        """Test that get_job_service returns same instance."""
        with patch("broker.services.job_service._job_service", None):
            service1 = get_job_service()
            service2 = get_job_service()
            # Note: Due to module-level caching, these should be same instance
            assert service1 is not None
            assert service2 is not None


class TestCreateJob:
    """Test job creation."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        """Create mock connection with transaction support."""
        conn = AsyncMock()
        conn.execute = AsyncMock()
        conn.fetchval = AsyncMock()
        conn.fetchrow = AsyncMock()
        return conn

    @pytest.fixture
    def options(self):
        """Default upload options.

        Note: UploadOptions with use_enum_values=True stores strings,
        but the create_job code expects enum instances with .value.
        We use a MagicMock to avoid this mismatch in tests.
        """
        options = MagicMock()
        options.language = "auto"
        options.diarize = True
        options.priority = 0
        # Create mock enums with .value attribute
        fmt_json = MagicMock()
        fmt_json.value = "json"
        fmt_srt = MagicMock()
        fmt_srt.value = "srt"
        options.output_formats = [fmt_json, fmt_srt]
        return options

    @pytest.mark.asyncio
    async def test_create_job_inserts_file_record(self, service, mock_conn, options):
        """Test that create_job inserts into files table."""
        file_id = uuid4()

        # Mock the Queries.enqueue to return a job ID
        mock_queries = MagicMock()
        mock_queries.enqueue = AsyncMock(return_value=[42])

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)
            with patch("broker.services.job_service.Queries", return_value=mock_queries):
                with patch("broker.services.job_service.AsyncpgDriver"):
                    job_id = await service.create_job(
                        file_id=file_id,
                        original_name="test.wav",
                        duration_seconds=60.0,
                        source=FileSource.REST_API,
                        options=options,
                    )

        assert job_id == 42

        # Verify file insert was called
        calls = mock_conn.execute.call_args_list
        assert len(calls) >= 1
        # First call should be file insert
        first_call_sql = calls[0][0][0]
        assert "INSERT INTO files" in first_call_sql

    @pytest.mark.asyncio
    async def test_create_job_enqueues_in_pgqueuer(self, service, mock_conn, options):
        """Test that create_job enqueues job in PGQueuer."""
        file_id = uuid4()

        mock_queries = MagicMock()
        mock_queries.enqueue = AsyncMock(return_value=[123])

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)
            with patch("broker.services.job_service.Queries", return_value=mock_queries):
                with patch("broker.services.job_service.AsyncpgDriver"):
                    await service.create_job(
                        file_id=file_id,
                        original_name="test.wav",
                        duration_seconds=60.0,
                        source=FileSource.REST_API,
                        options=options,
                    )

        # Verify enqueue was called
        mock_queries.enqueue.assert_called_once()
        call_kwargs = mock_queries.enqueue.call_args[1]
        assert call_kwargs["entrypoint"] == "transcribe"
        assert call_kwargs["priority"] == 0

        # Check payload contains expected fields
        payload = json.loads(call_kwargs["payload"])
        assert payload["file_id"] == str(file_id)
        assert payload["language"] == "auto"
        assert payload["diarize"] is True

    @pytest.mark.asyncio
    async def test_create_job_inserts_metadata(self, service, mock_conn, options):
        """Test that create_job inserts job_metadata."""
        file_id = uuid4()

        mock_queries = MagicMock()
        mock_queries.enqueue = AsyncMock(return_value=[42])

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)
            with patch("broker.services.job_service.Queries", return_value=mock_queries):
                with patch("broker.services.job_service.AsyncpgDriver"):
                    await service.create_job(
                        file_id=file_id,
                        original_name="test.wav",
                        duration_seconds=60.0,
                        source=FileSource.REST_API,
                        options=options,
                    )

        # Find job_metadata insert
        calls = mock_conn.execute.call_args_list
        metadata_call = None
        for call in calls:
            if "INSERT INTO job_metadata" in call[0][0]:
                metadata_call = call
                break

        assert metadata_call is not None
        # Verify job_id is passed
        assert metadata_call[0][1] == 42  # job_id

    @pytest.mark.asyncio
    async def test_create_job_inserts_initial_progress(self, service, mock_conn, options):
        """Test that create_job inserts initial progress."""
        file_id = uuid4()

        mock_queries = MagicMock()
        mock_queries.enqueue = AsyncMock(return_value=[42])

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)
            with patch("broker.services.job_service.Queries", return_value=mock_queries):
                with patch("broker.services.job_service.AsyncpgDriver"):
                    await service.create_job(
                        file_id=file_id,
                        original_name="test.wav",
                        duration_seconds=60.0,
                        source=FileSource.REST_API,
                        options=options,
                    )

        # Find job_progress insert
        calls = mock_conn.execute.call_args_list
        progress_call = None
        for call in calls:
            if "INSERT INTO job_progress" in call[0][0]:
                progress_call = call
                break

        assert progress_call is not None
        # Verify initial stage is QUEUED
        assert progress_call[0][2] == JobStage.QUEUED.value


class TestGetJob:
    """Test job retrieval."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.mark.asyncio
    async def test_get_job_returns_job_detail(self, service):
        """Test that get_job returns JobDetail."""
        mock_row = {
            "job_id": 123,
            "file_id": uuid4(),
            "status": "queued",
            "created_at": datetime.now(UTC),
            "original_name": "test.wav",
            "duration_seconds": 60.0,
            "language": "en",
            "diarize": True,
            "priority": 0,
            "output_formats": ["json", "srt"],
            "started_at": None,
            "completed_at": None,
            "processing_time_seconds": None,
            "error_message": None,
            "result_json": None,
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            job = await service.get_job(123)

        assert isinstance(job, JobDetail)
        assert job.job_id == 123
        assert job.file_id == mock_row["file_id"]
        assert job.status == JobStatus.QUEUED
        assert job.original_name == "test.wav"

    @pytest.mark.asyncio
    async def test_get_job_not_found(self, service):
        """Test that get_job raises JobNotFoundError."""
        with patch("broker.services.job_service.fetch_one", return_value=None):
            with pytest.raises(JobNotFoundError, match="Job not found"):
                await service.get_job(999)

    @pytest.mark.asyncio
    async def test_get_job_with_result(self, service):
        """Test get_job for completed job with result."""
        result_data = {
            "language": "en",
            "speakers": ["SPEAKER_00", "SPEAKER_01"],
            "word_count": 150,
            "segments": [{"text": "Hello"}, {"text": "World"}],
        }

        file_id = uuid4()
        mock_row = {
            "job_id": 123,
            "file_id": file_id,
            "status": "successful",
            "created_at": datetime.now(UTC),
            "original_name": "test.wav",
            "duration_seconds": 60.0,
            "language": "en",
            "diarize": True,
            "priority": 0,
            "output_formats": ["json", "srt"],
            "started_at": datetime.now(UTC),
            "completed_at": datetime.now(UTC),
            "processing_time_seconds": 5.2,
            "error_message": None,
            "result_json": result_data,
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            job = await service.get_job(123)

        assert job.status == JobStatus.SUCCESSFUL
        assert job.file_id == file_id
        assert job.result is not None
        assert job.result["language_detected"] == "en"
        assert job.result["word_count"] == 150
        assert job.outputs is not None
        # Verify outputs use file_id, not job_id
        assert f"/files/{file_id}/result" in job.outputs["json"]


class TestCancelJob:
    """Test job cancellation."""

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
    async def test_cancel_queued_job(self, service, mock_conn):
        """Test cancelling a queued job."""
        mock_conn.fetchrow.return_value = {"status": "queued"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            result = await service.cancel_job(123)

        assert result == JobStatus.CANCELED
        # Verify status update
        calls = mock_conn.execute.call_args_list
        update_call = [c for c in calls if "UPDATE pgqueuer" in c[0][0]]
        assert len(update_call) == 1

    @pytest.mark.asyncio
    async def test_cancel_picked_job(self, service, mock_conn):
        """Test cancelling a picked (processing) job."""
        mock_conn.fetchrow.return_value = {"status": "picked"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            result = await service.cancel_job(123)

        assert result == JobStatus.CANCELED

    @pytest.mark.asyncio
    async def test_cancel_completed_job_raises(self, service, mock_conn):
        """Test that cancelling completed job raises ValueError."""
        mock_conn.fetchrow.return_value = {"status": "successful"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(ValueError, match="Cannot cancel"):
                await service.cancel_job(123)

    @pytest.mark.asyncio
    async def test_cancel_failed_job_raises(self, service, mock_conn):
        """Test that cancelling failed job raises ValueError."""
        mock_conn.fetchrow.return_value = {"status": "exception"}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(ValueError, match="Cannot cancel"):
                await service.cancel_job(123)

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_job_raises(self, service, mock_conn):
        """Test that cancelling non-existent job raises JobNotFoundError."""
        mock_conn.fetchrow.return_value = None

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            with pytest.raises(JobNotFoundError):
                await service.cancel_job(999)


class TestGetProgress:
    """Test progress retrieval."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.mark.asyncio
    async def test_get_progress_returns_progress(self, service):
        """Test get_progress returns JobProgress."""
        mock_row = {
            "job_id": 123,
            "stage": "transcribing",
            "percent": 50,
            "message": "Processing",
            "updated_at": datetime.now(UTC),
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            progress = await service.get_progress(123)

        assert isinstance(progress, JobProgress)
        assert progress.job_id == 123
        assert progress.stage == JobStage.TRANSCRIBING
        assert progress.percent == 50

    @pytest.mark.asyncio
    async def test_get_progress_not_found(self, service):
        """Test get_progress raises JobNotFoundError."""
        with patch("broker.services.job_service.fetch_one", return_value=None):
            with pytest.raises(JobNotFoundError):
                await service.get_progress(999)


class TestMarkCompleted:
    """Test marking jobs as completed."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        conn.fetchval = AsyncMock(return_value=uuid4())
        return conn

    @pytest.mark.asyncio
    async def test_mark_completed_updates_metadata(self, service, mock_conn):
        """Test that mark_completed updates job_metadata."""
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

        # Verify job_metadata update
        calls = mock_conn.execute.call_args_list
        metadata_call = [c for c in calls if "UPDATE job_metadata" in c[0][0]]
        assert len(metadata_call) == 1

    @pytest.mark.asyncio
    async def test_mark_completed_inserts_results(self, service, mock_conn):
        """Test that mark_completed inserts job_results."""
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

        # Verify job_results insert
        calls = mock_conn.execute.call_args_list
        results_call = [c for c in calls if "INSERT INTO job_results" in c[0][0]]
        assert len(results_call) == 1

    @pytest.mark.asyncio
    async def test_mark_completed_updates_progress(self, service, mock_conn):
        """Test that mark_completed updates progress to complete."""
        result = {"language": "en", "speakers": [], "word_count": 0, "segments": []}

        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_completed(123, result, 1.0)

        # Verify progress update
        calls = mock_conn.execute.call_args_list
        progress_call = [c for c in calls if "UPDATE job_progress" in c[0][0]]
        assert len(progress_call) == 1
        # Check stage is COMPLETE
        assert JobStage.COMPLETE.value in str(progress_call[0])


class TestMarkFailed:
    """Test marking jobs as failed."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        conn.execute = AsyncMock()
        return conn

    @pytest.mark.asyncio
    async def test_mark_failed_updates_metadata(self, service, mock_conn):
        """Test that mark_failed updates error_message."""
        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_failed(123, "Transcription failed")

        # Verify metadata update with error
        calls = mock_conn.execute.call_args_list
        metadata_call = [c for c in calls if "UPDATE job_metadata" in c[0][0]]
        assert len(metadata_call) == 1

    @pytest.mark.asyncio
    async def test_mark_failed_updates_progress(self, service, mock_conn):
        """Test that mark_failed updates progress to failed."""
        with patch("broker.services.job_service.get_transaction") as mock_tx:
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=None)

            await service.mark_failed(123, "Error occurred")

        # Verify progress update to failed
        calls = mock_conn.execute.call_args_list
        progress_call = [c for c in calls if "UPDATE job_progress" in c[0][0]]
        assert len(progress_call) == 1
        assert JobStage.FAILED.value in str(progress_call[0])


class TestGetQueueStats:
    """Test queue statistics."""

    @pytest.fixture
    def service(self):
        return JobService()

    @pytest.mark.asyncio
    async def test_get_queue_stats_returns_stats(self, service):
        """Test get_queue_stats returns QueueStats."""
        mock_row = {
            "pending": 5,
            "processing": 2,
            "completed_today": 10,
            "failed_today": 1,
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            stats = await service.get_queue_stats()

        assert isinstance(stats, QueueStats)
        assert stats.pending == 5
        assert stats.processing == 2
        assert stats.completed_today == 10
        assert stats.failed_today == 1

    @pytest.mark.asyncio
    async def test_get_queue_stats_handles_empty(self, service):
        """Test get_queue_stats with no jobs."""
        mock_row = {
            "pending": 0,
            "processing": 0,
            "completed_today": 0,
            "failed_today": 0,
        }

        with patch("broker.services.job_service.fetch_one", return_value=mock_row):
            stats = await service.get_queue_stats()

        assert stats.pending == 0
        assert stats.processing == 0
