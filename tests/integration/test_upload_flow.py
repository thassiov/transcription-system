"""Integration tests for file upload flow.

Tests the upload -> queue -> pickup flow with real broker/worker/database
but mock speaches.
"""

import json
import time

import pytest

from tests.integration.conftest import BROKER_URL, wait_for_job_completion


class TestUploadFlow:
    """Test file upload and job creation flow."""

    def test_upload_creates_job(self, services_available, clean_db, http_client, sample_audio):
        """Test that uploading a file creates a job in the queue."""
        files = {"file": ("test-upload.wav", sample_audio, "audio/wav")}

        response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert response.status_code == 202
        data = response.json()
        assert "job_id" in data
        assert "file_id" in data
        assert data["status"] == "queued"
        assert data["original_name"] == "test-upload.wav"

    def test_upload_with_options(self, services_available, clean_db, http_client, sample_audio):
        """Test uploading with custom transcription options."""
        files = {"file": ("test-options.wav", sample_audio, "audio/wav")}
        form_data = {
            "options": json.dumps({
                "language": "en",
                "diarize": False,
                "output_formats": ["json", "txt"],
            })
        }

        response = http_client.post(f"{BROKER_URL}/upload", files=files, data=form_data)

        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "queued"

        # Verify options were stored
        job_response = http_client.get(f"{BROKER_URL}/jobs/{data['job_id']}")
        job = job_response.json()
        assert job["options"]["language"] == "en"
        assert job["options"]["diarize"] is False

    def test_upload_invalid_file_type(self, services_available, http_client):
        """Test that uploading invalid file type returns 400."""
        files = {"file": ("test.txt", b"hello world", "text/plain")}

        response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert response.status_code == 400
        assert "not supported" in response.json()["detail"].lower()

    def test_upload_missing_file(self, services_available, http_client):
        """Test that uploading without file returns 400."""
        response = http_client.post(f"{BROKER_URL}/upload")

        assert response.status_code in (400, 422)

    def test_job_status_transitions(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that job status transitions correctly: queued -> picked -> successful."""
        files = {"file": ("test-status.wav", sample_audio, "audio/wav")}

        # Upload
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        # Initial status should be queued
        status_response = http_client.get(f"{BROKER_URL}/jobs/{job_id}")
        assert status_response.json()["status"] in ("queued", "picked")

        # Wait for completion
        final_status = wait_for_job_completion(http_client, job_id)
        assert final_status["status"] == "successful"
        assert final_status["completed_at"] is not None


class TestJobQueue:
    """Test job queue behavior."""

    def test_multiple_uploads_queued(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that multiple uploads are properly queued."""
        job_ids = []

        # Upload 3 files
        for i in range(3):
            files = {"file": (f"test-queue-{i}.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            assert response.status_code == 202
            job_ids.append(response.json()["job_id"])

        # All should complete
        for job_id in job_ids:
            status = wait_for_job_completion(http_client, job_id, timeout=60)
            assert status["status"] == "successful"

    def test_list_jobs(self, services_available, clean_db, http_client, sample_audio):
        """Test listing jobs endpoint."""
        # Upload a file
        files = {"file": ("test-list.wav", sample_audio, "audio/wav")}
        http_client.post(f"{BROKER_URL}/upload", files=files)

        # List jobs
        response = http_client.get(f"{BROKER_URL}/jobs")

        assert response.status_code == 200
        data = response.json()
        assert "jobs" in data
        assert "total" in data
        assert data["total"] >= 1

    def test_batch_status(self, services_available, clean_db, http_client, sample_audio):
        """Test batch job status endpoint."""
        job_ids = []

        # Upload 2 files
        for i in range(2):
            files = {"file": (f"test-batch-{i}.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            job_ids.append(response.json()["job_id"])

        # Get batch status
        response = http_client.post(
            f"{BROKER_URL}/jobs/batch",
            json={"job_ids": job_ids},
        )

        assert response.status_code == 200
        data = response.json()
        assert "jobs" in data
        assert len(data["jobs"]) == 2
