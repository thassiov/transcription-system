"""
Unit and integration tests for job management.

Tests both:
- orchestrator/jobs.py (JobManager) 
- shared/jobs.py (database operations)

Integration tests require PostgreSQL running on localhost:5433.
Start with: docker run -d --name test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=transcription -p 5433:5432 postgres:15
"""

import sys
import os
import hashlib
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

import pytest

# Add paths
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'orchestrator'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'shared'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_config():
    """Default configuration."""
    return {
        "transcription": {
            "diarize": True,
            "language": "auto",
            "mode": "batch",
        },
        "database": {
            "host": "localhost",
            "port": 5433,
            "name": "transcription",
            "user": "postgres",
            "password": "test",
        },
    }


@pytest.fixture
def sample_audio_file(tmp_path):
    """Create a sample audio file for testing."""
    audio = tmp_path / "test_audio.mp3"
    audio.write_bytes(b"fake audio content for testing " * 100)
    return audio


@pytest.fixture
def sample_video_file(tmp_path):
    """Create a sample video file for testing."""
    video = tmp_path / "test_video.mp4"
    video.write_bytes(b"fake video content for testing " * 500)
    return video


def calculate_checksum(path: Path) -> str:
    """Calculate SHA256 checksum matching the implementation."""
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            sha256.update(block)
    return sha256.hexdigest()


# ---------------------------------------------------------------------------
# JobManager - In-Memory Mode (Database Unavailable)
# ---------------------------------------------------------------------------

class TestJobManagerInMemory:
    """Test JobManager when database is not available."""
    
    @pytest.fixture
    def job_manager(self, mock_config):
        """Create JobManager with database unavailable."""
        # Import from orchestrator explicitly
        import importlib
        import orchestrator.jobs as orch_jobs
        importlib.reload(orch_jobs)
        
        # Patch to force in-memory mode
        with patch.object(orch_jobs, '_db_available', False):
            manager = orch_jobs.JobManager(mock_config)
            assert not manager._use_db
            yield manager
    
    def test_create_job_returns_id(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        
        assert job_id is not None
        assert len(job_id) == 12  # Checksum prefix
    
    def test_create_job_stores_metadata(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        job = job_manager.get_job(job_id)
        
        assert job is not None
        assert job["source_filename"] == "test_audio.mp3"
        assert job["status"] == "pending"
        assert "source_checksum" in job
    
    def test_create_job_nonexistent_file_returns_none(self, job_manager):
        job_id = job_manager.create_job("/nonexistent/file.mp3")
        
        assert job_id is None
    
    def test_create_job_duplicate_returns_none(self, job_manager, sample_audio_file):
        job_id1 = job_manager.create_job(str(sample_audio_file))
        job_id2 = job_manager.create_job(str(sample_audio_file))
        
        assert job_id1 is not None
        assert job_id2 is None  # Duplicate
    
    def test_start_job(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        result = job_manager.start_job(job_id)
        
        assert result is True
        job = job_manager.get_job(job_id)
        assert job["status"] == "processing"
        assert "started_at" in job
    
    def test_start_job_nonexistent_returns_false(self, job_manager):
        result = job_manager.start_job("nonexistent_id")
        
        assert result is False
    
    def test_update_stage(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        job_manager.start_job(job_id)
        job_manager.update_stage(job_id, "transcribing", 50)
        
        job = job_manager.get_job(job_id)
        assert job["stage"] == "transcribing"
        assert job["progress"] == 50
    
    def test_complete_job(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        job_manager.start_job(job_id)
        
        result_data = {
            "duration": 120.0,
            "language": "en",
            "segments": [{"text": "Hello"}],
        }
        success = job_manager.complete_job(job_id, result_data, "/output")
        
        assert success is True
        job = job_manager.get_job(job_id)
        assert job["status"] == "completed"
        assert "completed_at" in job
        assert job["result"] == result_data
    
    def test_fail_job(self, job_manager, sample_audio_file):
        job_id = job_manager.create_job(str(sample_audio_file))
        job_manager.start_job(job_id)
        
        will_retry = job_manager.fail_job(job_id, "Test error", retry=True)
        
        # In-memory mode doesn't support retry logic
        assert will_retry is False
        job = job_manager.get_job(job_id)
        assert job["status"] == "failed"
        assert job["error"] == "Test error"
    
    def test_get_queue_stats(self, job_manager, tmp_path):
        # Create multiple jobs
        file1 = tmp_path / "file1.mp3"
        file1.write_bytes(b"content1")
        file2 = tmp_path / "file2.mp3"
        file2.write_bytes(b"content2")
        file3 = tmp_path / "file3.mp3"
        file3.write_bytes(b"content3")
        
        job1 = job_manager.create_job(str(file1))
        job2 = job_manager.create_job(str(file2))
        job3 = job_manager.create_job(str(file3))
        
        job_manager.start_job(job1)
        job_manager.complete_job(job1, {"duration": 10}, "/out")
        job_manager.start_job(job2)
        job_manager.fail_job(job2, "error")
        # job3 remains pending
        
        stats = job_manager.get_queue_stats()
        
        assert stats["pending"] == 1
        assert stats["completed"] == 1
        assert stats["failed"] == 1
    
    def test_get_pending_jobs(self, job_manager, tmp_path):
        file1 = tmp_path / "file1.mp3"
        file1.write_bytes(b"content1")
        file2 = tmp_path / "file2.mp3"
        file2.write_bytes(b"content2")
        
        job1 = job_manager.create_job(str(file1))
        job2 = job_manager.create_job(str(file2))
        job_manager.start_job(job1)  # No longer pending
        
        pending = job_manager.get_pending_jobs()
        
        assert len(pending) == 1
        assert pending[0]["id"] == job2
    
    def test_is_duplicate(self, job_manager, sample_audio_file):
        assert job_manager.is_duplicate(str(sample_audio_file)) is False
        
        job_manager.create_job(str(sample_audio_file))
        
        assert job_manager.is_duplicate(str(sample_audio_file)) is True
    
    def test_database_available_property(self, job_manager):
        assert job_manager.database_available is False


# ---------------------------------------------------------------------------
# Job Lifecycle Tests (In-Memory)
# ---------------------------------------------------------------------------

class TestJobLifecycle:
    """Test complete job lifecycle flows."""
    
    @pytest.fixture
    def job_manager(self, mock_config):
        import importlib
        import orchestrator.jobs as orch_jobs
        importlib.reload(orch_jobs)
        
        with patch.object(orch_jobs, '_db_available', False):
            yield orch_jobs.JobManager(mock_config)
    
    def test_happy_path_lifecycle(self, job_manager, sample_audio_file):
        """Test: create -> start -> update stages -> complete."""
        # Create
        job_id = job_manager.create_job(str(sample_audio_file))
        assert job_manager.get_job(job_id)["status"] == "pending"
        
        # Start
        job_manager.start_job(job_id)
        assert job_manager.get_job(job_id)["status"] == "processing"
        
        # Update stages
        job_manager.update_stage(job_id, "extracting", 0)
        job_manager.update_stage(job_id, "transcribing", 50)
        job_manager.update_stage(job_id, "diarizing", 75)
        job_manager.update_stage(job_id, "merging", 90)
        
        # Complete
        result = {"duration": 60.0, "segments": [], "speakers": ["A", "B"]}
        job_manager.complete_job(job_id, result, "/output")
        
        job = job_manager.get_job(job_id)
        assert job["status"] == "completed"
        assert job["result"]["duration"] == 60.0
    
    def test_failure_lifecycle(self, job_manager, sample_audio_file):
        """Test: create -> start -> fail."""
        job_id = job_manager.create_job(str(sample_audio_file))
        job_manager.start_job(job_id)
        job_manager.update_stage(job_id, "transcribing", 30)
        
        job_manager.fail_job(job_id, "CUDA out of memory")
        
        job = job_manager.get_job(job_id)
        assert job["status"] == "failed"
        assert "CUDA" in job["error"]
    
    def test_multiple_jobs_parallel(self, job_manager, tmp_path):
        """Test multiple jobs can be tracked simultaneously."""
        files = []
        job_ids = []
        
        for i in range(5):
            f = tmp_path / f"file{i}.mp3"
            f.write_bytes(f"content{i}".encode() * 100)
            files.append(f)
            job_ids.append(job_manager.create_job(str(f)))
        
        # Start all
        for job_id in job_ids:
            job_manager.start_job(job_id)
        
        # Complete some, fail some
        job_manager.complete_job(job_ids[0], {"duration": 10}, "/out")
        job_manager.complete_job(job_ids[1], {"duration": 20}, "/out")
        job_manager.fail_job(job_ids[2], "error")
        # 3 and 4 remain processing
        
        stats = job_manager.get_queue_stats()
        assert stats["completed"] == 2
        assert stats["failed"] == 1
        assert stats["processing"] == 2


# ---------------------------------------------------------------------------
# Edge Cases
# ---------------------------------------------------------------------------

class TestJobManagerEdgeCases:
    @pytest.fixture
    def job_manager(self, mock_config):
        import importlib
        import orchestrator.jobs as orch_jobs
        importlib.reload(orch_jobs)
        
        with patch.object(orch_jobs, '_db_available', False):
            yield orch_jobs.JobManager(mock_config)
    
    def test_complete_nonexistent_job(self, job_manager):
        result = job_manager.complete_job("nonexistent", {"duration": 10})
        assert result is False
    
    def test_fail_nonexistent_job(self, job_manager):
        result = job_manager.fail_job("nonexistent", "error")
        assert result is False
    
    def test_get_nonexistent_job(self, job_manager):
        job = job_manager.get_job("nonexistent")
        assert job is None
    
    def test_empty_queue_stats(self, job_manager):
        stats = job_manager.get_queue_stats()
        
        assert stats["pending"] == 0
        assert stats["processing"] == 0
        assert stats["completed"] == 0
        assert stats["failed"] == 0
    
    def test_job_with_unicode_filename(self, job_manager, tmp_path):
        f = tmp_path / "音声ファイル.mp3"
        f.write_bytes(b"content")
        
        job_id = job_manager.create_job(str(f))
        
        assert job_id is not None
        job = job_manager.get_job(job_id)
        assert "音声ファイル" in job["source_filename"]


# ---------------------------------------------------------------------------
# Database Integration Tests
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def db_available():
    """Check if test database is available."""
    try:
        import psycopg2
        conn = psycopg2.connect(
            host="localhost",
            port=5433,
            dbname="transcription",
            user="postgres",
            password="test",
        )
        conn.close()
        return True
    except Exception:
        return False


@pytest.fixture
def db_session(db_available):
    """Set up database connection and clean state."""
    if not db_available:
        pytest.skip("PostgreSQL not available on localhost:5433")
    
    # Set environment for database connection (using POSTGRES_* vars that shared/db.py expects)
    os.environ["POSTGRES_HOST"] = "localhost"
    os.environ["POSTGRES_PORT"] = "5433"
    os.environ["POSTGRES_DB"] = "transcription"
    os.environ["POSTGRES_USER"] = "postgres"
    os.environ["POSTGRES_PASSWORD"] = "test"
    
    # Import and initialize - reset cached engine to pick up new env vars
    try:
        import importlib
        import shared.db as db_module
        
        # Reset cached engine/session factory
        db_module._engine = None
        db_module._session_factory = None
        importlib.reload(db_module)
        
        from shared.db import init_db, get_engine, session_scope
        from shared.models import Base
        from sqlalchemy import text
        
        engine = get_engine()
        Base.metadata.create_all(engine)
        
        yield session_scope
        
        # Clean up - drop all data
        with session_scope() as session:
            session.execute(text("TRUNCATE TABLE jobs CASCADE"))
            session.execute(text("TRUNCATE TABLE workers CASCADE"))
    except Exception as e:
        pytest.skip(f"Database setup failed: {e}")


@pytest.mark.integration
class TestDatabaseJobOperations:
    """Integration tests for shared/jobs.py with real PostgreSQL."""
    
    def test_create_job(self, db_session, sample_audio_file):
        from shared.jobs import create_job, get_job
        
        job = create_job(str(sample_audio_file), priority=5)
        
        assert job is not None
        assert job.source_filename == "test_audio.mp3"
        assert job.priority == 5
        assert job.status == "pending"
        
        # Verify it's in the database
        retrieved = get_job(job.id)
        assert retrieved is not None
        assert retrieved.id == job.id
    
    def test_create_job_file_not_found(self, db_session):
        from shared.jobs import create_job
        
        with pytest.raises(FileNotFoundError):
            create_job("/nonexistent/file.mp3")
    
    def test_find_duplicate_job(self, db_session, sample_audio_file):
        from shared.jobs import create_job, find_duplicate_job, _calculate_checksum
        
        job = create_job(str(sample_audio_file))
        checksum = _calculate_checksum(sample_audio_file)
        
        duplicate = find_duplicate_job(checksum)
        
        assert duplicate is not None
        assert duplicate.id == job.id
    
    def test_find_duplicate_no_match(self, db_session):
        from shared.jobs import find_duplicate_job
        
        result = find_duplicate_job("nonexistent_checksum_12345")
        
        assert result is None
    
    def test_claim_next_job(self, db_session, tmp_path):
        from shared.jobs import create_job, claim_next_job, get_job
        
        # Create multiple jobs with different priorities
        file1 = tmp_path / "low_priority.mp3"
        file1.write_bytes(b"content1")
        file2 = tmp_path / "high_priority.mp3"
        file2.write_bytes(b"content2")
        
        job_low = create_job(str(file1), priority=1)
        job_high = create_job(str(file2), priority=10)
        
        # Claim should return high priority first
        claimed = claim_next_job("worker-1")
        
        assert claimed is not None
        assert claimed.id == job_high.id
        assert claimed.status == "processing"
        assert claimed.worker_id == "worker-1"
    
    def test_claim_next_job_empty_queue(self, db_session):
        from shared.jobs import claim_next_job
        
        claimed = claim_next_job("worker-1")
        
        assert claimed is None
    
    def test_complete_job(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, complete_job, get_job
        
        job = create_job(str(sample_audio_file))
        claim_next_job("worker-1")
        
        result = {
            "duration": 120.0,
            "language": "en",
            "processing_time": 30.0,
            "realtime_factor": 4.0,
            "speakers": ["SPEAKER_00", "SPEAKER_01"],
            "segments": [
                {"start": 0, "end": 60, "text": "Hello"},
                {"start": 60, "end": 120, "text": "World"},
            ],
        }
        
        complete_job(job.id, result, "/output/dir", ["json", "srt"])
        
        completed = get_job(job.id)
        assert completed.status == "completed"
        assert completed.language == "en"
        assert len(completed.speakers) == 2
        assert completed.segment_count == 2
        assert completed.output_dir == "/output/dir"
    
    def test_fail_job_with_retry(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, fail_job, get_job
        
        job = create_job(str(sample_audio_file))
        claim_next_job("worker-1")
        
        will_retry = fail_job(job.id, "CUDA out of memory", retry=True)
        
        assert will_retry is True
        
        failed = get_job(job.id)
        assert failed.status == "pending"  # Back to pending for retry
        assert failed.retry_count == 1
        assert failed.error_message == "CUDA out of memory"
        assert failed.next_retry_at is not None
    
    def test_fail_job_permanent(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, fail_job, get_job
        from shared.models import Job
        
        job = create_job(str(sample_audio_file))
        
        # Set max_retries to 0 to force permanent failure
        with db_session() as session:
            db_job = session.get(Job, job.id)
            db_job.max_retries = 0
        
        claim_next_job("worker-1")
        will_retry = fail_job(job.id, "Permanent error", retry=True)
        
        assert will_retry is False
        
        failed = get_job(job.id)
        assert failed.status == "failed"
    
    def test_cancel_job(self, db_session, sample_audio_file):
        from shared.jobs import create_job, cancel_job, get_job
        
        job = create_job(str(sample_audio_file))
        
        cancelled = cancel_job(job.id)
        
        assert cancelled is True
        
        result = get_job(job.id)
        assert result.status == "cancelled"
    
    def test_cancel_processing_job_fails(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, cancel_job
        
        job = create_job(str(sample_audio_file))
        claim_next_job("worker-1")  # Now processing
        
        cancelled = cancel_job(job.id)
        
        assert cancelled is False  # Can't cancel processing jobs
    
    def test_get_queue_stats(self, db_session, tmp_path):
        from shared.jobs import create_job, claim_next_job, complete_job, fail_job, get_queue_stats
        
        # Create various jobs
        files = [tmp_path / f"file{i}.mp3" for i in range(5)]
        for i, f in enumerate(files):
            f.write_bytes(f"content{i}".encode())
        
        jobs = [create_job(str(f)) for f in files]
        
        # Process some
        claim_next_job("worker-1")
        complete_job(jobs[0].id, {"duration": 10, "segments": []})
        
        claim_next_job("worker-1")
        fail_job(jobs[1].id, "error", retry=False)
        
        claim_next_job("worker-1")  # Now processing
        
        stats = get_queue_stats()
        
        assert stats["pending"] == 2
        assert stats["processing"] == 1
        assert stats["completed"] == 1
        assert stats["failed"] == 1
    
    def test_recover_stale_jobs(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, recover_stale_jobs, get_job
        from shared.models import Job
        from datetime import datetime, timedelta
        
        job = create_job(str(sample_audio_file))
        claim_next_job("worker-1")
        
        # Manually set started_at to 3 hours ago (stale)
        with db_session() as session:
            db_job = session.get(Job, job.id)
            db_job.started_at = datetime.utcnow() - timedelta(hours=3)
        
        recovered = recover_stale_jobs(stale_threshold_seconds=3600)  # 1 hour
        
        assert recovered == 1
        
        result = get_job(job.id)
        assert result.status == "pending"  # Reset to pending
        assert result.worker_id is None
    
    def test_update_job_stage(self, db_session, sample_audio_file):
        from shared.jobs import create_job, claim_next_job, update_job_stage, get_job
        
        job = create_job(str(sample_audio_file))
        claim_next_job("worker-1")
        
        update_job_stage(job.id, "transcribing", 50)
        
        result = get_job(job.id)
        assert result.stage == "transcribing"
        assert result.progress_percent == 50
    
    def test_get_pending_jobs_ordered_by_priority(self, db_session, tmp_path):
        from shared.jobs import create_job, get_pending_jobs
        
        files = [tmp_path / f"file{i}.mp3" for i in range(3)]
        for f in files:
            f.write_bytes(b"content")
        
        create_job(str(files[0]), priority=1)
        create_job(str(files[1]), priority=10)
        create_job(str(files[2]), priority=5)
        
        pending = get_pending_jobs(limit=10)
        
        assert len(pending) == 3
        # Should be ordered by priority DESC
        assert pending[0].priority == 10
        assert pending[1].priority == 5
        assert pending[2].priority == 1


# ---------------------------------------------------------------------------
# Checksum Tests
# ---------------------------------------------------------------------------

class TestChecksumCalculation:
    def test_checksum_is_deterministic(self, sample_audio_file):
        checksum1 = calculate_checksum(sample_audio_file)
        checksum2 = calculate_checksum(sample_audio_file)
        
        assert checksum1 == checksum2
    
    def test_different_files_different_checksums(self, tmp_path):
        file1 = tmp_path / "file1.mp3"
        file1.write_bytes(b"content1")
        file2 = tmp_path / "file2.mp3"
        file2.write_bytes(b"content2")
        
        assert calculate_checksum(file1) != calculate_checksum(file2)
    
    def test_checksum_is_sha256(self, sample_audio_file):
        checksum = calculate_checksum(sample_audio_file)
        
        # SHA256 produces 64 hex characters
        assert len(checksum) == 64
        assert all(c in "0123456789abcdef" for c in checksum)
