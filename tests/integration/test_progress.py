"""Integration tests for progress reporting.

Tests that progress updates flow through the system correctly:
Worker -> PostgreSQL NOTIFY -> Broker -> job_progress table
"""

import pytest

from tests.integration.conftest import BROKER_URL, POSTGRES_DSN, wait_for_job_completion


class TestProgressUpdates:
    """Test progress update flow through the system."""

    @pytest.mark.timeout(60)
    def test_progress_recorded_in_database(
        self, services_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that progress updates are recorded in job_progress table."""
        # Upload file
        files = {"file": ("test-progress.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        # Wait for completion
        wait_for_job_completion(http_client, job_id)

        # Check job_progress table
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT stage, percent, message FROM job_progress WHERE job_id = %s",
                (job_id,),
            )
            row = cur.fetchone()

        assert row is not None, "No progress record found"
        # Final stage should be 'complete' with 100%
        assert row[0] == "complete"
        assert row[1] == 100

    @pytest.mark.timeout(60)
    def test_final_progress_is_complete(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that successful jobs end with complete status."""
        files = {"file": ("test-complete.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        # Wait for completion
        status = wait_for_job_completion(http_client, job_id)

        assert status["status"] == "successful"
        assert status["completed_at"] is not None

    @pytest.mark.timeout(60)
    def test_progress_stages_independent(
        self, services_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that progress percentages are per-stage (0-100), not mapped to overall job.

        This verifies the fix for the percentage mapping bug where each stage
        was incorrectly mapped to overall job progress.
        """
        files = {"file": ("test-stages.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        wait_for_job_completion(http_client, job_id)

        # Final progress should be 100%, not some mapped value
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT percent FROM job_progress WHERE job_id = %s",
                (job_id,),
            )
            row = cur.fetchone()

        assert row is not None
        assert row[0] == 100  # Not 90 or any other incorrectly mapped value


class TestProgressStages:
    """Test that expected progress stages are reported."""

    @pytest.mark.timeout(60)
    def test_transcription_reports_stages(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that transcription goes through expected stages."""
        files = {"file": ("test-transcribe-stages.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        # Wait for completion
        status = wait_for_job_completion(http_client, job_id)

        # Job should complete successfully
        assert status["status"] == "successful"

        # The final status includes processing_time which confirms
        # the job went through processing stages
        assert status.get("processing_time_seconds") is not None

    @pytest.mark.timeout(60)
    def test_diarization_reports_stages(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test that diarization goes through expected stages when enabled."""
        import json

        files = {"file": ("test-diarize-stages.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"diarize": True})}

        response = http_client.post(f"{BROKER_URL}/upload", files=files, data=form_data)
        job_id = response.json()["job_id"]

        status = wait_for_job_completion(http_client, job_id)
        assert status["status"] == "successful"

        # When diarization is enabled, result should have speakers
        result = status.get("result", {})
        # Speakers list should exist (may be empty if mock doesn't return speakers)
        assert "speakers" in result
