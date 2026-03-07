"""Pytest configuration for integration tests.

Integration tests use:
- Real broker, worker, and database
- Mock Speaches (fast, deterministic responses)

This enables testing component interactions without needing a GPU.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg2
import pytest

# Service URLs (can be overridden via environment)
BROKER_URL = os.environ.get("ECHO_BROKER_URL", "http://localhost:8180")
WORKER_METRICS_URL = os.environ.get("ECHO_WORKER_METRICS_URL", "http://localhost:9190")
MOCK_SPEACHES_URL = os.environ.get("ECHO_SPEACHES_URL", "http://localhost:8100")
POSTGRES_DSN = os.environ.get(
    "ECHO_POSTGRES_DSN",
    "postgresql://echo:echo@localhost:5434/echo_test",
)

# Test timeouts
JOB_TIMEOUT = 30  # seconds to wait for job completion
SERVICE_STARTUP_TIMEOUT = 30  # seconds to wait for services to start


def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line(
        "markers",
        "integration: marks tests as integration tests (require services running)",
    )


def pytest_collection_modifyitems(config, items):
    """Add integration marker to all tests in this directory."""
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)


def _wait_for_service(url: str, timeout: float = SERVICE_STARTUP_TIMEOUT) -> bool:
    """Wait for a service to become available."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            response = httpx.get(url, timeout=2)
            if response.status_code == 200:
                return True
        except httpx.RequestError:
            pass
        time.sleep(0.5)
    return False


@pytest.fixture(scope="session")
def services_available():
    """Check that all required services are available.

    This fixture runs once per test session and skips all tests
    if the required services aren't running.
    """
    services = [
        ("broker", f"{BROKER_URL}/health"),
        ("worker", f"{WORKER_METRICS_URL}/health"),
        ("mock-speaches", f"{MOCK_SPEACHES_URL}/health"),
    ]

    for name, url in services:
        try:
            response = httpx.get(url, timeout=5)
            if response.status_code != 200:
                pytest.skip(f"{name} not healthy: {response.status_code}")
        except httpx.RequestError as e:
            pytest.skip(f"{name} not available at {url}: {e}")

    # Check postgres
    try:
        conn = psycopg2.connect(POSTGRES_DSN)
        conn.close()
    except Exception as e:
        pytest.skip(f"postgres not available: {e}")

    return True


@pytest.fixture(scope="session")
def db_connection(services_available):
    """Session-scoped database connection."""
    conn = psycopg2.connect(POSTGRES_DSN)
    yield conn
    conn.close()


@pytest.fixture
def clean_db(db_connection):
    """Clean the database before and after each test.

    Waits for any in-progress jobs to complete before cleaning.
    """
    _wait_for_jobs_to_complete(db_connection)
    _clean_all_tables(db_connection)
    yield
    _wait_for_jobs_to_complete(db_connection)
    _clean_all_tables(db_connection)


def _wait_for_jobs_to_complete(db_connection, timeout: float = 30):
    """Wait for all in-progress jobs to complete."""
    start = time.time()
    while time.time() - start < timeout:
        with db_connection.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pgqueuer WHERE status = 'picked'")
            count = cur.fetchone()[0]
            if count == 0:
                return
        time.sleep(0.5)


def _clean_all_tables(db_connection):
    """Delete all test data from database."""
    with db_connection.cursor() as cur:
        # Order matters due to foreign keys
        cur.execute("DELETE FROM job_results")
        cur.execute("DELETE FROM job_progress")
        cur.execute("DELETE FROM job_metadata")
        cur.execute("DELETE FROM files")
        cur.execute("DELETE FROM pgqueuer_log")
        cur.execute("DELETE FROM pgqueuer")
    db_connection.commit()


@pytest.fixture
def http_client():
    """HTTP client for making requests."""
    with httpx.Client(timeout=30) as client:
        yield client


@pytest.fixture
def sample_audio():
    """Create a minimal valid WAV file for testing.

    This is a 16kHz mono PCM WAV with ~62ms of silence.
    """
    # WAV header for 16kHz mono 16-bit PCM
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

    return (
        riff
        + file_size
        + wave
        + fmt
        + fmt_size
        + audio_format
        + num_channels
        + sample_rate
        + byte_rate
        + block_align
        + bits_per_sample
        + data
        + data_size
        + b"\x00" * 1000
    )


@pytest.fixture
def broker_url():
    """Return the broker URL."""
    return BROKER_URL


@pytest.fixture
def mock_speaches_url():
    """Return the mock speaches URL."""
    return MOCK_SPEACHES_URL


def wait_for_job_completion(
    client: httpx.Client,
    job_id: str,
    timeout: float = JOB_TIMEOUT,
    poll_interval: float = 0.5,
) -> dict:
    """Wait for a job to complete or fail.

    Args:
        client: HTTP client
        job_id: Job ID to monitor
        timeout: Maximum time to wait
        poll_interval: Time between status checks

    Returns:
        Final job status dict

    Raises:
        TimeoutError: If job doesn't complete within timeout
        RuntimeError: If job status can't be retrieved
    """
    start = time.time()
    while time.time() - start < timeout:
        response = client.get(f"{BROKER_URL}/jobs/{job_id}")
        if response.status_code != 200:
            raise RuntimeError(f"Failed to get job status: {response.status_code}")

        status = response.json()
        if status["status"] in ("successful", "failed", "canceled"):
            return status

        time.sleep(poll_interval)

    raise TimeoutError(f"Job {job_id} did not complete within {timeout}s")
