"""Tests for the local SQLite registry."""

from pathlib import Path

import pytest

from client.config import Settings, configure
from client.registry import FileStatus, Registry


@pytest.fixture
def temp_registry(tmp_path: Path) -> Registry:
    """Create a registry with a temporary database."""
    # Configure settings with temp directory
    configure(Settings(registry_dir=tmp_path))
    return Registry(db_path=tmp_path / "test_registry.db")


class TestRegistry:
    """Test Registry class."""

    def test_add_file(self, temp_registry: Registry) -> None:
        """Test adding a file to the registry."""
        path = Path("/test/video.mp4")
        record_id = temp_registry.add(path, file_size=1024, file_hash="abc123")

        assert record_id > 0

        record = temp_registry.get_by_path(path)
        assert record is not None
        assert record.local_path == str(path)
        assert record.filename == "video.mp4"
        assert record.file_size == 1024
        assert record.file_hash == "abc123"
        assert record.status == FileStatus.PENDING

    def test_get_by_path_not_found(self, temp_registry: Registry) -> None:
        """Test get_by_path returns None for non-existent file."""
        record = temp_registry.get_by_path(Path("/nonexistent"))
        assert record is None

    def test_get_by_job_id(self, temp_registry: Registry) -> None:
        """Test retrieving by job ID."""
        path = Path("/test/video.mp4")
        temp_registry.add(path)
        temp_registry.update_job(path, 123, "file-uuid-123", "http://broker:8080")

        record = temp_registry.get_by_job_id(123)
        assert record is not None
        assert record.job_id == 123
        assert record.file_id == "file-uuid-123"
        assert record.broker_url == "http://broker:8080"
        assert record.status == FileStatus.PROCESSING

    def test_get_by_job_id_not_found(self, temp_registry: Registry) -> None:
        """Test get_by_job_id returns None for non-existent job."""
        record = temp_registry.get_by_job_id(999)
        assert record is None

    def test_get_by_status(self, temp_registry: Registry) -> None:
        """Test filtering by status."""
        temp_registry.add(Path("/test/pending1.mp4"))
        temp_registry.add(Path("/test/pending2.mp4"))
        temp_registry.add(Path("/test/failed.mp4"))
        temp_registry.mark_failed(Path("/test/failed.mp4"), "Error")

        pending = temp_registry.get_by_status(FileStatus.PENDING)
        failed = temp_registry.get_by_status(FileStatus.FAILED)

        assert len(pending) == 2
        assert len(failed) == 1
        assert failed[0].error == "Error"

    def test_update_status(self, temp_registry: Registry) -> None:
        """Test updating file status."""
        path = Path("/test/video.mp4")
        temp_registry.add(path)

        temp_registry.update_status(path, FileStatus.EXTRACTING)
        record = temp_registry.get_by_path(path)
        assert record is not None
        assert record.status == FileStatus.EXTRACTING

    def test_update_audio(self, temp_registry: Registry) -> None:
        """Test updating audio extraction info."""
        path = Path("/test/video.mp4")
        audio_path = Path("/tmp/audio.wav")
        temp_registry.add(path)

        temp_registry.update_audio(path, audio_path, 120.5)
        record = temp_registry.get_by_path(path)
        assert record is not None
        assert record.audio_path == str(audio_path)
        assert record.audio_duration == 120.5

    def test_mark_completed(self, temp_registry: Registry) -> None:
        """Test marking a file as completed."""
        path = Path("/test/video.mp4")
        output_dir = Path("/test/video/")
        temp_registry.add(path)

        temp_registry.mark_completed(path, output_dir)
        record = temp_registry.get_by_path(path)
        assert record is not None
        assert record.status == FileStatus.COMPLETED
        assert record.result_downloaded is True
        assert record.output_dir == str(output_dir)
        assert record.completed_at is not None

    def test_mark_failed(self, temp_registry: Registry) -> None:
        """Test marking a file as failed."""
        path = Path("/test/video.mp4")
        temp_registry.add(path)

        temp_registry.mark_failed(path, "Network error")
        record = temp_registry.get_by_path(path)
        assert record is not None
        assert record.status == FileStatus.FAILED
        assert record.error == "Network error"

    def test_get_stats(self, temp_registry: Registry) -> None:
        """Test getting status statistics."""
        temp_registry.add(Path("/test/pending1.mp4"))
        temp_registry.add(Path("/test/pending2.mp4"))
        temp_registry.add(Path("/test/failed.mp4"))
        temp_registry.mark_failed(Path("/test/failed.mp4"), "Error")
        temp_registry.add(Path("/test/completed.mp4"))
        temp_registry.mark_completed(Path("/test/completed.mp4"), Path("/out"))

        stats = temp_registry.get_stats()
        assert stats["pending"] == 2
        assert stats["failed"] == 1
        assert stats["completed"] == 1

    def test_count_by_status(self, temp_registry: Registry) -> None:
        """Test counting files by status."""
        temp_registry.add(Path("/test/pending1.mp4"))
        temp_registry.add(Path("/test/pending2.mp4"))
        temp_registry.add(Path("/test/pending3.mp4"))

        count = temp_registry.count_by_status(FileStatus.PENDING)
        assert count == 3

    def test_get_all_job_ids(self, temp_registry: Registry) -> None:
        """Test getting all job IDs."""
        temp_registry.add(Path("/test/video1.mp4"))
        temp_registry.add(Path("/test/video2.mp4"))
        temp_registry.add(Path("/test/video3.mp4"))

        temp_registry.update_job(Path("/test/video1.mp4"), 1, "file-uuid-1", "http://broker")
        temp_registry.update_job(Path("/test/video2.mp4"), 2, "file-uuid-2", "http://broker")

        # Get all job IDs
        all_jobs = temp_registry.get_all_job_ids()
        assert set(all_jobs) == {1, 2}

        # Get job IDs filtered by status
        processing_jobs = temp_registry.get_all_job_ids(FileStatus.PROCESSING)
        assert set(processing_jobs) == {1, 2}

        pending_jobs = temp_registry.get_all_job_ids(FileStatus.PENDING)
        assert pending_jobs == []


class TestFileStatus:
    """Test FileStatus enum."""

    def test_status_values(self) -> None:
        """Test status string values."""
        assert FileStatus.PENDING.value == "pending"
        assert FileStatus.EXTRACTING.value == "extracting"
        assert FileStatus.UPLOADING.value == "uploading"
        assert FileStatus.PROCESSING.value == "processing"
        assert FileStatus.COMPLETED.value == "completed"
        assert FileStatus.FAILED.value == "failed"

    def test_status_from_string(self) -> None:
        """Test creating status from string."""
        assert FileStatus("pending") == FileStatus.PENDING
        assert FileStatus("completed") == FileStatus.COMPLETED
