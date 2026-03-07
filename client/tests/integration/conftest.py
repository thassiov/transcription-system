"""Pytest configuration for client integration tests.

These tests verify the client works correctly with a real broker.
They require broker and worker services to be running.

Run with: pytest client/tests/integration/ -v
"""

import os
import time

import httpx
import pytest

# Service URLs (can be overridden via environment)
BROKER_URL = os.environ.get("ECHO_BROKER_URL", "http://localhost:8180")
POSTGRES_DSN = os.environ.get(
    "ECHO_POSTGRES_DSN",
    "postgresql://echo:echo@localhost:5434/echo_test",
)

# Test timeouts
JOB_TIMEOUT = 30  # seconds to wait for job completion
SERVICE_STARTUP_TIMEOUT = 10  # seconds to wait for services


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


@pytest.fixture(scope="session")
def broker_available():
    """Check that the broker is available.

    Skips all tests if broker isn't running.
    """
    try:
        response = httpx.get(f"{BROKER_URL}/health", timeout=5)
        if response.status_code != 200:
            pytest.skip(f"broker not healthy: {response.status_code}")
    except httpx.RequestError as e:
        pytest.skip(f"broker not available at {BROKER_URL}: {e}")

    return True


@pytest.fixture(scope="session")
def db_connection(broker_available):
    """Session-scoped database connection for cleanup."""
    import psycopg2

    try:
        conn = psycopg2.connect(POSTGRES_DSN)
        yield conn
        conn.close()
    except Exception as e:
        pytest.skip(f"postgres not available: {e}")


@pytest.fixture
def clean_db(db_connection):
    """Clean the database before each test."""
    _clean_all_tables(db_connection)
    yield
    _clean_all_tables(db_connection)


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
def broker_url():
    """Return the broker URL."""
    return BROKER_URL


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
def sample_audio_file(tmp_path, sample_audio):
    """Create a sample audio file on disk."""
    audio_file = tmp_path / "test.wav"
    audio_file.write_bytes(sample_audio)
    return audio_file


def wait_for_job(
    broker_url: str,
    job_id: int,
    timeout: float = JOB_TIMEOUT,
) -> dict:
    """Wait for a job to complete.

    Args:
        broker_url: Broker base URL
        job_id: Job ID to monitor
        timeout: Maximum seconds to wait

    Returns:
        Final job status dict

    Raises:
        TimeoutError: If job doesn't complete
    """
    start = time.time()
    while time.time() - start < timeout:
        response = httpx.get(f"{broker_url}/jobs/{job_id}", timeout=5)
        if response.status_code == 200:
            status = response.json()
            if status["status"] in ("successful", "exception", "canceled"):
                return status
        time.sleep(0.5)

    raise TimeoutError(f"Job {job_id} did not complete within {timeout}s")
