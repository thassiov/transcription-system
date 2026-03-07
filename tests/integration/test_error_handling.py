"""Integration tests for error handling.

Tests various failure scenarios and error recovery.
"""

import json

import pytest

from tests.integration.conftest import (
    BROKER_URL,
    MOCK_SPEACHES_URL,
    wait_for_job_completion,
)


class TestSpeachesFailure:
    """Test handling of Speaches service failures."""

    @pytest.mark.timeout(60)
    def test_speaches_failure_marks_job_failed(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that Speaches failure results in failed job status."""
        # Configure mock to fail
        config_response = http_client.post(
            f"{MOCK_SPEACHES_URL}/config",
            json={"fail_rate": 1.0},
        )

        # Skip test if mock doesn't support /config endpoint
        if config_response.status_code != 200:
            pytest.skip("Mock speaches doesn't support /config endpoint")

        try:
            # Upload file
            files = {"file": ("test-fail.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            job_id = response.json()["job_id"]

            # Wait for job - should fail
            status = wait_for_job_completion(http_client, job_id)

            assert status["status"] == "failed"
            # Error message should be recorded
            assert status.get("error") is not None or "error" in str(status)

        finally:
            # Reset mock config
            http_client.post(
                f"{MOCK_SPEACHES_URL}/config",
                json={"fail_rate": 0.0},
            )

    @pytest.mark.timeout(60)
    def test_failed_job_progress_shows_failed(
        self, services_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that failed jobs have proper progress state."""
        # Configure mock to fail
        config_response = http_client.post(
            f"{MOCK_SPEACHES_URL}/config",
            json={"fail_rate": 1.0},
        )

        if config_response.status_code != 200:
            pytest.skip("Mock speaches doesn't support /config endpoint")

        try:
            files = {"file": ("test-fail-progress.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            job_id = response.json()["job_id"]

            wait_for_job_completion(http_client, job_id)

            # Check progress table
            with db_connection.cursor() as cur:
                cur.execute(
                    "SELECT stage, message FROM job_progress WHERE job_id = %s",
                    (job_id,),
                )
                row = cur.fetchone()

            # Should have failed stage
            if row:
                assert row[0] == "failed"
                assert row[1] is not None  # Error message

        finally:
            http_client.post(
                f"{MOCK_SPEACHES_URL}/config",
                json={"fail_rate": 0.0},
            )


class TestInvalidInput:
    """Test handling of invalid input."""

    def test_invalid_job_id_returns_404(self, services_available, http_client):
        """Test that non-existent job ID returns 404."""
        response = http_client.get(f"{BROKER_URL}/jobs/999999999")
        assert response.status_code == 404

    def test_invalid_file_id_returns_404(self, services_available, http_client):
        """Test that non-existent file ID returns 404."""
        fake_uuid = "00000000-0000-0000-0000-000000000000"
        response = http_client.get(f"{BROKER_URL}/files/{fake_uuid}/result")
        assert response.status_code == 404

    def test_invalid_format_returns_error(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test requesting invalid output format."""
        # First upload and complete a job
        files = {"file": ("test-format.wav", sample_audio, "audio/wav")}
        upload_response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        wait_for_job_completion(http_client, job_id)

        # Request invalid format
        response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "invalid_format"},
        )

        # Should return an error (400 or 404)
        assert response.status_code in (400, 404, 422)


class TestDatabaseConsistency:
    """Test database state consistency after various scenarios."""

    @pytest.mark.timeout(60)
    def test_completed_job_has_metadata(
        self, services_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that completed jobs have all required metadata."""
        files = {"file": ("test-metadata.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        wait_for_job_completion(http_client, job_id)

        # Check job_metadata table
        with db_connection.cursor() as cur:
            cur.execute(
                """
                SELECT completed_at, processing_time_seconds
                FROM job_metadata
                WHERE job_id = %s
                """,
                (job_id,),
            )
            row = cur.fetchone()

        assert row is not None, "Job metadata not found"
        assert row[0] is not None  # completed_at
        assert row[1] is not None  # processing_time_seconds

    @pytest.mark.timeout(60)
    def test_completed_job_moves_to_log(
        self, services_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that completed jobs are moved to pgqueuer_log."""
        files = {"file": ("test-log.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        wait_for_job_completion(http_client, job_id)

        # Check pgqueuer_log table
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT status FROM pgqueuer_log WHERE job_id = %s ORDER BY created DESC LIMIT 1",
                (job_id,),
            )
            row = cur.fetchone()

        assert row is not None, "Job not found in pgqueuer_log"
        assert row[0] == "successful"
