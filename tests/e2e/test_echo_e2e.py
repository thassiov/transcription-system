"""
End-to-end tests for the Echo transcription system.

Tests the full pipeline:
1. Upload file to broker
2. Job queued in PostgreSQL
3. Worker picks up job
4. Worker transcribes via Speaches
5. Worker uploads result to broker
6. Result downloadable from broker

Prerequisites:
    docker compose -f tests/e2e/docker-compose.yml up -d --build
    
Run:
    pytest tests/e2e/test_echo_e2e.py -v
    
Cleanup:
    docker compose -f tests/e2e/docker-compose.yml down -v
"""

import os
import time
from pathlib import Path

import httpx
import psycopg2
import pytest

# Service URLs
BROKER_URL = os.environ.get("ECHO_BROKER_URL", "http://localhost:8180")
WORKER_METRICS_URL = os.environ.get("ECHO_WORKER_METRICS_URL", "http://localhost:9190")
SPEACHES_URL = os.environ.get("ECHO_SPEACHES_URL", "http://localhost:8100")
POSTGRES_DSN = os.environ.get(
    "ECHO_POSTGRES_DSN",
    "postgresql://echo:echo@localhost:5434/echo_test",
)

# Timeouts
JOB_TIMEOUT = 30  # seconds to wait for job completion
POLL_INTERVAL = 0.5  # seconds between status checks


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def stack_available():
    """Check that all services are available."""
    services = [
        ("broker", f"{BROKER_URL}/health"),
        ("worker", f"{WORKER_METRICS_URL}/health"),
        ("speaches", f"{SPEACHES_URL}/health"),
    ]

    for name, url in services:
        try:
            response = httpx.get(url, timeout=5)
            if response.status_code != 200:
                pytest.skip(f"{name} not healthy: {response.status_code}")
        except httpx.RequestError as e:
            pytest.skip(f"{name} not available: {e}")

    # Check postgres
    try:
        conn = psycopg2.connect(POSTGRES_DSN)
        conn.close()
    except Exception as e:
        pytest.skip(f"postgres not available: {e}")

    return True


@pytest.fixture(scope="module")
def db_connection():
    """Get a database connection."""
    conn = psycopg2.connect(POSTGRES_DSN)
    yield conn
    conn.close()


@pytest.fixture
def clean_db(db_connection):
    """Clean the database before each test."""
    with db_connection.cursor() as cur:
        # Order matters due to foreign keys
        cur.execute("DELETE FROM job_results")
        cur.execute("DELETE FROM job_progress")
        cur.execute("DELETE FROM job_metadata")
        cur.execute("DELETE FROM files")
        cur.execute("DELETE FROM pgqueuer")
    db_connection.commit()
    yield
    # Cleanup after test
    with db_connection.cursor() as cur:
        cur.execute("DELETE FROM job_results")
        cur.execute("DELETE FROM job_progress")
        cur.execute("DELETE FROM job_metadata")
        cur.execute("DELETE FROM files")
        cur.execute("DELETE FROM pgqueuer")
    db_connection.commit()


@pytest.fixture
def sample_audio():
    """Create a minimal WAV file for testing."""
    # Minimal valid WAV header (44 bytes) + some data
    riff = b"RIFF"
    file_size = (44 + 1000 - 8).to_bytes(4, "little")
    wave = b"WAVE"
    fmt = b"fmt "
    fmt_size = (16).to_bytes(4, "little")
    audio_format = (1).to_bytes(2, "little")  # PCM
    num_channels = (1).to_bytes(2, "little")
    sample_rate = (16000).to_bytes(4, "little")
    byte_rate = (32000).to_bytes(4, "little")
    block_align = (2).to_bytes(2, "little")
    bits_per_sample = (16).to_bytes(2, "little")
    data = b"data"
    data_size = (1000).to_bytes(4, "little")

    wav_content = (
        riff + file_size + wave +
        fmt + fmt_size + audio_format + num_channels +
        sample_rate + byte_rate + block_align + bits_per_sample +
        data + data_size + b"\x00" * 1000
    )
    return wav_content


@pytest.fixture
def http_client():
    """Create an HTTP client."""
    with httpx.Client(timeout=30) as client:
        yield client


# -----------------------------------------------------------------------------
# Helper Functions
# -----------------------------------------------------------------------------


def wait_for_job_completion(
    client: httpx.Client,
    job_id: str,
    timeout: float = JOB_TIMEOUT,
) -> dict:
    """Wait for a job to complete or fail.
    
    Returns the final job status.
    """
    start = time.time()
    while time.time() - start < timeout:
        response = client.get(f"{BROKER_URL}/jobs/{job_id}")
        if response.status_code != 200:
            raise RuntimeError(f"Failed to get job status: {response.status_code}")

        status = response.json()
        if status["status"] in ("successful", "failed", "canceled"):
            return status

        time.sleep(POLL_INTERVAL)

    raise TimeoutError(f"Job {job_id} did not complete within {timeout}s")


# -----------------------------------------------------------------------------
# Tests
# -----------------------------------------------------------------------------


class TestHealthEndpoints:
    """Test health endpoints are responding."""

    def test_broker_health(self, stack_available, http_client):
        """Test broker health endpoint."""
        response = http_client.get(f"{BROKER_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] in ("healthy", "degraded")
        assert "database" in data
        assert "storage" in data

    def test_worker_health(self, stack_available, http_client):
        """Test worker health endpoint."""
        response = http_client.get(f"{WORKER_METRICS_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"

    def test_speaches_health(self, stack_available, http_client):
        """Test mock speaches health endpoint."""
        response = http_client.get(f"{SPEACHES_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"


class TestUploadEndpoint:
    """Test file upload functionality."""

    def test_upload_audio_file(self, stack_available, clean_db, http_client, sample_audio):
        """Test uploading an audio file."""
        files = {"file": ("test.wav", sample_audio, "audio/wav")}

        response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert response.status_code == 202
        data = response.json()
        assert "job_id" in data
        assert data["status"] == "queued"
        assert data["original_name"] == "test.wav"

    def test_upload_with_options(self, stack_available, clean_db, http_client, sample_audio):
        """Test uploading with custom options."""
        files = {"file": ("test.wav", sample_audio, "audio/wav")}
        data = {"options": '{"language": "en", "diarize": false}'}

        response = http_client.post(f"{BROKER_URL}/upload", files=files, data=data)

        assert response.status_code == 202
        result = response.json()
        assert result["status"] == "queued"

    def test_upload_invalid_file_type(self, stack_available, http_client):
        """Test uploading an invalid file type."""
        files = {"file": ("test.txt", b"hello world", "text/plain")}

        response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert response.status_code == 400
        assert "not supported" in response.json()["detail"].lower()


class TestFullPipeline:
    """Test the complete transcription pipeline."""

    @pytest.mark.timeout(60)
    def test_upload_process_download(
        self, stack_available, clean_db, http_client, sample_audio
    ):
        """Test full pipeline: upload -> process -> download."""
        # 1. Upload file
        files = {"file": ("test-pipeline.wav", sample_audio, "audio/wav")}
        upload_response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert upload_response.status_code == 202
        upload_data = upload_response.json()
        job_id = upload_data["job_id"]
        file_id = upload_data["file_id"]  # UUID for file operations

        # 2. Wait for job to complete
        final_status = wait_for_job_completion(http_client, job_id)

        assert final_status["status"] == "successful", f"Job failed: {final_status.get('error')}"
        assert final_status["completed_at"] is not None
        # processing_time may be 0 for very fast mock transcriptions
        assert final_status.get("processing_time_seconds") is not None

        # 3. Download result (using file_id, not job_id)
        result_response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "json"},
        )

        assert result_response.status_code == 200
        result = result_response.json()
        assert "text" in result or "segments" in result

    @pytest.mark.timeout(60)
    def test_multiple_jobs_sequential(
        self, stack_available, clean_db, http_client, sample_audio
    ):
        """Test processing multiple jobs sequentially."""
        job_ids = []

        # Upload 3 files
        for i in range(3):
            files = {"file": (f"test-seq-{i}.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            assert response.status_code == 202
            job_ids.append(response.json()["job_id"])

        # Wait for all to complete
        for job_id in job_ids:
            status = wait_for_job_completion(http_client, job_id)
            assert status["status"] == "successful"


class TestJobManagement:
    """Test job listing and status endpoints."""

    def test_list_jobs(self, stack_available, clean_db, http_client, sample_audio):
        """Test listing jobs."""
        # Upload a file first
        files = {"file": ("test-list.wav", sample_audio, "audio/wav")}
        http_client.post(f"{BROKER_URL}/upload", files=files)

        # List jobs
        response = http_client.get(f"{BROKER_URL}/jobs")

        assert response.status_code == 200
        data = response.json()
        assert "jobs" in data
        assert "total" in data
        assert data["total"] >= 1

    def test_get_job_status(self, stack_available, clean_db, http_client, sample_audio):
        """Test getting individual job status."""
        # Upload a file
        files = {"file": ("test-status.wav", sample_audio, "audio/wav")}
        upload_response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = upload_response.json()["job_id"]

        # Get status
        response = http_client.get(f"{BROKER_URL}/jobs/{job_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["job_id"] == job_id
        assert data["original_name"] == "test-status.wav"
        assert data["status"] in ("queued", "picked", "successful", "failed")

    def test_get_nonexistent_job(self, stack_available, http_client):
        """Test getting a non-existent job."""
        fake_id = 999999  # Non-existent integer job ID
        response = http_client.get(f"{BROKER_URL}/jobs/{fake_id}")

        assert response.status_code == 404

    def test_batch_status(self, stack_available, clean_db, http_client, sample_audio):
        """Test batch status endpoint."""
        # Upload two files
        job_ids = []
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


class TestMetrics:
    """Test metrics endpoints."""

    def test_broker_metrics(self, stack_available, http_client):
        """Test broker Prometheus metrics endpoint."""
        response = http_client.get(f"{BROKER_URL}/metrics")

        assert response.status_code == 200
        assert "echo_" in response.text or "HELP" in response.text

    def test_worker_metrics(self, stack_available, http_client):
        """Test worker Prometheus metrics endpoint."""
        response = http_client.get(f"{WORKER_METRICS_URL}/metrics")

        assert response.status_code == 200
        # Worker metrics should be in Prometheus format
        assert "echo_worker" in response.text or "HELP" in response.text


class TestErrorHandling:
    """Test error handling scenarios."""

    def test_speaches_failure(self, stack_available, clean_db, http_client, sample_audio):
        """Test handling of Speaches failure."""
        # Configure mock to fail
        http_client.post(
            f"{SPEACHES_URL}/config",
            json={"fail_rate": 1.0},
        )

        try:
            # Upload file
            files = {"file": ("test-fail.wav", sample_audio, "audio/wav")}
            response = http_client.post(f"{BROKER_URL}/upload", files=files)
            job_id = response.json()["job_id"]

            # Wait for job - should fail
            status = wait_for_job_completion(http_client, job_id)

            assert status["status"] == "failed"
            assert status.get("error") is not None

        finally:
            # Reset mock config
            http_client.post(
                f"{SPEACHES_URL}/config",
                json={"fail_rate": 0.0},
            )


class TestDatabaseState:
    """Test database state consistency."""

    def test_job_recorded_in_db(
        self, stack_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that jobs are properly recorded in the database."""
        # Upload file
        files = {"file": ("test-db.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        # Check database
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT id, status, original_name FROM jobs WHERE id = %s",
                (job_id,),
            )
            row = cur.fetchone()

        assert row is not None
        assert str(row[0]) == job_id
        assert row[2] == "test-db.wav"

    @pytest.mark.timeout(60)
    def test_job_completion_updates_db(
        self, stack_available, clean_db, db_connection, http_client, sample_audio
    ):
        """Test that job completion updates database."""
        # Upload and wait for completion
        files = {"file": ("test-db-complete.wav", sample_audio, "audio/wav")}
        response = http_client.post(f"{BROKER_URL}/upload", files=files)
        job_id = response.json()["job_id"]

        wait_for_job_completion(http_client, job_id)

        # Check database
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT status, completed_at, processing_time_seconds FROM jobs WHERE id = %s",
                (job_id,),
            )
            row = cur.fetchone()

        assert row[0] == "successful"
        assert row[1] is not None  # completed_at
        assert row[2] is not None  # processing_time_seconds
