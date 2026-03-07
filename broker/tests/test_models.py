"""Tests for Pydantic models."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from broker.models import (
    FileSource,
    JobBatchRequest,
    JobProgress,
    JobStage,
    JobStatus,
    JobSummary,
    OutputFormat,
    UploadOptions,
    UploadResponse,
)

# Note: JobDetail is not tested here as it requires more complex setup


class TestUploadOptions:
    """Test UploadOptions model."""

    def test_defaults(self) -> None:
        """Test default values."""
        options = UploadOptions()

        assert options.language == "auto"
        assert options.diarize is True
        assert options.priority == 0
        assert OutputFormat.JSON in options.output_formats
        assert OutputFormat.SRT in options.output_formats
        assert OutputFormat.TXT in options.output_formats

    def test_custom_values(self) -> None:
        """Test custom values."""
        options = UploadOptions(
            language="en",
            diarize=False,
            priority=10,
            output_formats=[OutputFormat.JSON],
        )

        assert options.language == "en"
        assert options.diarize is False
        assert options.priority == 10
        assert options.output_formats == [OutputFormat.JSON]

    def test_priority_validation(self) -> None:
        """Test priority range validation."""
        # Valid range
        UploadOptions(priority=-100)
        UploadOptions(priority=100)

        # Invalid range
        with pytest.raises(ValidationError):
            UploadOptions(priority=-101)

        with pytest.raises(ValidationError):
            UploadOptions(priority=101)


class TestUploadResponse:
    """Test UploadResponse model."""

    def test_creation(self) -> None:
        """Test creating an upload response."""
        job_id = 42
        file_id = uuid4()
        response = UploadResponse(
            job_id=job_id,
            file_id=file_id,
            original_name="test.mp4",
            duration_seconds=120.5,
            file_size_bytes=1024000,
        )

        assert response.job_id == job_id
        assert response.file_id == file_id
        assert response.status == JobStatus.QUEUED
        assert response.original_name == "test.mp4"
        assert response.duration_seconds == 120.5
        assert response.file_size_bytes == 1024000
        assert response.message == "File queued for transcription"


class TestJobSummary:
    """Test JobSummary model."""

    def test_creation(self) -> None:
        """Test creating a job summary."""
        job_id = 123
        now = datetime.now(UTC)

        summary = JobSummary(
            job_id=job_id,
            status=JobStatus.SUCCESSFUL,
            original_name="meeting.mp4",
            duration_seconds=3600.0,
            created_at=now,
            completed_at=now,
            processing_time_seconds=120.5,
        )

        assert summary.job_id == job_id
        assert summary.status == JobStatus.SUCCESSFUL


class TestJobProgress:
    """Test JobProgress model."""

    def test_creation(self) -> None:
        """Test creating job progress."""
        job_id = 456
        now = datetime.now(UTC)

        progress = JobProgress(
            job_id=job_id,
            stage=JobStage.TRANSCRIBING,
            percent=45,
            message="Processing segment 45/100",
            updated_at=now,
        )

        assert progress.job_id == job_id
        assert progress.stage == JobStage.TRANSCRIBING
        assert progress.percent == 45

    def test_percent_validation(self) -> None:
        """Test percent range validation."""
        job_id = 789
        now = datetime.now(UTC)

        # Valid range
        JobProgress(job_id=job_id, stage=JobStage.QUEUED, percent=0, updated_at=now)
        JobProgress(job_id=job_id, stage=JobStage.COMPLETE, percent=100, updated_at=now)

        # Invalid range
        with pytest.raises(ValidationError):
            JobProgress(job_id=job_id, stage=JobStage.QUEUED, percent=-1, updated_at=now)

        with pytest.raises(ValidationError):
            JobProgress(job_id=job_id, stage=JobStage.QUEUED, percent=101, updated_at=now)


class TestJobBatchRequest:
    """Test JobBatchRequest model."""

    def test_creation(self) -> None:
        """Test creating a batch request."""
        job_ids = list(range(1, 6))
        request = JobBatchRequest(job_ids=job_ids)

        assert len(request.job_ids) == 5

    def test_validation_min_length(self) -> None:
        """Test minimum length validation."""
        with pytest.raises(ValidationError):
            JobBatchRequest(job_ids=[])

    def test_validation_max_length(self) -> None:
        """Test maximum length validation."""
        job_ids = list(range(101))

        with pytest.raises(ValidationError):
            JobBatchRequest(job_ids=job_ids)


class TestEnums:
    """Test enum values."""

    def test_job_status_values(self) -> None:
        """Test JobStatus enum values."""
        assert JobStatus.QUEUED.value == "queued"
        assert JobStatus.PICKED.value == "picked"
        assert JobStatus.SUCCESSFUL.value == "successful"
        assert JobStatus.EXCEPTION.value == "exception"
        assert JobStatus.CANCELED.value == "canceled"

    def test_job_stage_values(self) -> None:
        """Test JobStage enum values."""
        assert JobStage.QUEUED.value == "queued"
        assert JobStage.DOWNLOADING.value == "downloading"
        assert JobStage.TRANSCRIBING.value == "transcribing"
        assert JobStage.DIARIZING.value == "diarizing"
        assert JobStage.UPLOADING.value == "uploading"
        assert JobStage.COMPLETE.value == "complete"
        assert JobStage.FAILED.value == "failed"

    def test_file_source_values(self) -> None:
        """Test FileSource enum values."""
        assert FileSource.REST_API.value == "rest_api"
        assert FileSource.WEB_UI.value == "web_ui"
        assert FileSource.DIRECTORY_WATCH.value == "directory_watch"
        assert FileSource.REMOTE_CLIENT.value == "remote_client"

    def test_output_format_values(self) -> None:
        """Test OutputFormat enum values."""
        assert OutputFormat.JSON.value == "json"
        assert OutputFormat.SRT.value == "srt"
        assert OutputFormat.VTT.value == "vtt"
        assert OutputFormat.TXT.value == "txt"
