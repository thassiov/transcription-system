"""Tests for job management endpoints."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from broker.models import (
    JobBatchStatus,
    JobDetail,
    JobProgress,
    JobStage,
    JobStatus,
    JobSummary,
    UploadOptions,
)
from broker.services.job_service import JobNotFoundError, get_job_service
from broker.tests.conftest import create_test_app


class TestListJobs:
    """Test GET /jobs endpoint."""

    @pytest.fixture
    def client_with_jobs(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        # Create sample jobs
        now = datetime.now(timezone.utc)
        jobs = [
            JobSummary(
                job_id=uuid4(),
                status=JobStatus.SUCCESSFUL,
                original_name="meeting1.mp4",
                duration_seconds=3600.0,
                created_at=now,
                completed_at=now,
                processing_time_seconds=120.0,
            ),
            JobSummary(
                job_id=uuid4(),
                status=JobStatus.QUEUED,
                original_name="meeting2.mp4",
                duration_seconds=1800.0,
                created_at=now,
            ),
        ]
        mock_job_service.list_jobs.return_value = (jobs, 2)

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_job_service

        # Clean up
        app.dependency_overrides.clear()

    def test_list_jobs_default(self, client_with_jobs):
        """Test listing jobs with default parameters."""
        client, mock_service = client_with_jobs

        response = client.get("/jobs")

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["jobs"]) == 2
        assert data["limit"] == 50
        assert data["offset"] == 0

    def test_list_jobs_with_pagination(self, client_with_jobs):
        """Test listing jobs with pagination."""
        client, mock_service = client_with_jobs

        response = client.get("/jobs?limit=10&offset=5")

        assert response.status_code == 200
        mock_service.list_jobs.assert_called_with(
            status=None,
            limit=10,
            offset=5,
        )

    def test_list_jobs_with_status_filter(self, client_with_jobs):
        """Test listing jobs with status filter."""
        client, mock_service = client_with_jobs

        response = client.get("/jobs?status=queued")

        assert response.status_code == 200
        mock_service.list_jobs.assert_called_with(
            status=JobStatus.QUEUED,
            limit=50,
            offset=0,
        )


class TestGetJob:
    """Test GET /jobs/{id} endpoint."""

    @pytest.fixture
    def client_with_job(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        now = datetime.now(timezone.utc)
        job_id = uuid4()
        job = JobDetail(
            job_id=job_id,
            status=JobStatus.SUCCESSFUL,
            original_name="meeting.mp4",
            duration_seconds=3600.0,
            created_at=now,
            started_at=now,
            completed_at=now,
            processing_time_seconds=120.0,
            options=UploadOptions(),
            result={"language_detected": "en", "word_count": 1000},
            outputs={"json": f"/files/{job_id}/result?format=json"},
        )
        mock_job_service.get_job.return_value = job

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_job_service, job_id

        # Clean up
        app.dependency_overrides.clear()

    def test_get_job_success(self, client_with_job):
        """Test getting a job that exists."""
        client, _, job_id = client_with_job

        response = client.get(f"/jobs/{job_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["job_id"] == str(job_id)
        assert data["status"] == "successful"
        assert data["original_name"] == "meeting.mp4"

    def test_get_job_not_found(self, client_with_job):
        """Test getting a non-existent job."""
        client, mock_service, _ = client_with_job
        missing_id = uuid4()
        mock_service.get_job.side_effect = JobNotFoundError(f"Job not found: {missing_id}")

        response = client.get(f"/jobs/{missing_id}")

        assert response.status_code == 404


class TestBatchStatus:
    """Test POST /jobs/batch endpoint."""

    @pytest.fixture
    def client_with_batch(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        job_ids = [uuid4() for _ in range(3)]
        batch_result = {
            str(job_ids[0]): JobBatchStatus(
                status=JobStatus.SUCCESSFUL,
                completed_at=datetime.now(timezone.utc),
            ),
            str(job_ids[1]): JobBatchStatus(
                status=JobStatus.PICKED,
                stage=JobStage.TRANSCRIBING,
                percent=45,
            ),
            str(job_ids[2]): JobBatchStatus(
                status=JobStatus.QUEUED,
            ),
        }
        mock_job_service.get_batch_status.return_value = batch_result

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_job_service, job_ids

        # Clean up
        app.dependency_overrides.clear()

    def test_batch_status(self, client_with_batch):
        """Test batch status check."""
        client, _, job_ids = client_with_batch

        response = client.post(
            "/jobs/batch",
            json={"job_ids": [str(jid) for jid in job_ids]},
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["jobs"]) == 3


class TestCancelJob:
    """Test DELETE /jobs/{id} endpoint."""

    @pytest.fixture
    def client_with_cancel(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()
        mock_job_service.cancel_job.return_value = JobStatus.CANCELED

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_job_service

        # Clean up
        app.dependency_overrides.clear()

    def test_cancel_job_success(self, client_with_cancel):
        """Test cancelling a queued job."""
        client, _ = client_with_cancel
        job_id = uuid4()

        response = client.delete(f"/jobs/{job_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "canceled"
        assert data["message"] == "Job cancelled"

    def test_cancel_job_not_found(self, client_with_cancel):
        """Test cancelling a non-existent job."""
        client, mock_service = client_with_cancel
        mock_service.cancel_job.side_effect = JobNotFoundError("Job not found")

        response = client.delete(f"/jobs/{uuid4()}")

        assert response.status_code == 404

    def test_cancel_job_conflict(self, client_with_cancel):
        """Test cancelling an already completed job."""
        client, mock_service = client_with_cancel
        mock_service.cancel_job.side_effect = ValueError("Cannot cancel completed job")

        response = client.delete(f"/jobs/{uuid4()}")

        assert response.status_code == 409


class TestGetProgress:
    """Test GET /jobs/{id}/progress endpoint."""

    @pytest.fixture
    def client_with_progress(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        job_id = uuid4()
        progress = JobProgress(
            job_id=job_id,
            stage=JobStage.TRANSCRIBING,
            percent=45,
            message="Processing segment 45/100",
            updated_at=datetime.now(timezone.utc),
        )
        mock_job_service.get_progress.return_value = progress

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_job_service, job_id

        # Clean up
        app.dependency_overrides.clear()

    def test_get_progress_success(self, client_with_progress):
        """Test getting job progress."""
        client, _, job_id = client_with_progress

        response = client.get(f"/jobs/{job_id}/progress")

        assert response.status_code == 200
        data = response.json()
        assert data["stage"] == "transcribing"
        assert data["percent"] == 45
        assert data["message"] == "Processing segment 45/100"

    def test_get_progress_not_found(self, client_with_progress):
        """Test getting progress for non-existent job."""
        client, mock_service, _ = client_with_progress
        mock_service.get_progress.side_effect = JobNotFoundError("Job not found")

        response = client.get(f"/jobs/{uuid4()}/progress")

        assert response.status_code == 404
