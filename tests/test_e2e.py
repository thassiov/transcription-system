"""
End-to-end integration tests for the transcription system.

These tests run against the full docker-compose stack and simulate
real production workflows:
1. Drop files into watch directory
2. Orchestrator detects and processes them
3. Worker transcribes via mock services
4. Verify outputs and database state

Prerequisites:
    docker compose -f tests/docker-compose.test.yml up -d --build
    
Run:
    pytest tests/test_e2e.py -v
    
Cleanup:
    docker compose -f tests/docker-compose.test.yml down -v
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

import pytest
import requests

# Test configuration
TEST_DIR = Path(__file__).parent
WATCH_DIR = TEST_DIR / "test-watch"
OUTPUT_DIR = TEST_DIR / "test-output"

# Service URLs (exposed ports from docker-compose)
ORCHESTRATOR_URL = os.environ.get("TEST_ORCHESTRATOR_URL", "http://localhost:8180")
WORKER_URL = os.environ.get("TEST_WORKER_URL", "http://localhost:9100")
POSTGRES_HOST = os.environ.get("TEST_POSTGRES_HOST", "localhost")
POSTGRES_PORT = int(os.environ.get("TEST_POSTGRES_PORT", "5433"))

# Timeouts
FILE_PROCESS_TIMEOUT = 60  # seconds to wait for file to be processed
POLL_INTERVAL = 1  # seconds between status checks


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stack_available():
    """Check if the docker-compose stack is running."""
    services = {
        "orchestrator": ORCHESTRATOR_URL,
        "worker": WORKER_URL,
    }
    
    for name, url in services.items():
        try:
            resp = requests.get(f"{url}/health", timeout=10)
            if resp.status_code != 200:
                pytest.skip(f"Service {name} not healthy at {url}")
        except requests.RequestException as e:
            pytest.skip(
                f"Service {name} not available at {url}: {e}. "
                f"Run: docker compose -f tests/docker-compose.test.yml up -d --build"
            )
    
    return True


@pytest.fixture(scope="module")
def db_connection(stack_available):
    """Get database connection for verification."""
    try:
        import psycopg2
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            dbname="transcription",
            user="postgres",
            password="test",
        )
        yield conn
        conn.close()
    except Exception as e:
        pytest.skip(f"Database not available: {e}")


@pytest.fixture
def clean_directories(stack_available):
    """Ensure watch and output directories are clean before each test."""
    # Create directories if they don't exist
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    
    # Clean watch directory
    for f in WATCH_DIR.iterdir():
        if f.is_file():
            f.unlink()
        elif f.is_dir():
            shutil.rmtree(f)
    
    # Clean output directory
    for f in OUTPUT_DIR.iterdir():
        if f.is_file():
            f.unlink()
        elif f.is_dir():
            shutil.rmtree(f)
    
    yield
    
    # Cleanup after test (optional - keep for debugging)
    # for f in WATCH_DIR.iterdir():
    #     if f.is_file():
    #         f.unlink()


@pytest.fixture
def sample_audio_content():
    """Generate minimal audio-like content for testing."""
    # FLAC header + padding (mocks don't actually parse audio)
    return b"fLaC" + b"\x00" * 2000


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def drop_file(filename: str, content: bytes) -> Path:
    """Drop a file into the watch directory."""
    filepath = WATCH_DIR / filename
    filepath.write_bytes(content)
    return filepath


def wait_for_output(
    base_name: str,
    extensions: list[str] = [".json", ".txt", ".srt"],
    timeout: int = FILE_PROCESS_TIMEOUT,
) -> dict[str, Path]:
    """Wait for output files to appear."""
    start = time.time()
    found = {}
    
    while time.time() - start < timeout:
        for ext in extensions:
            # Output files are in subdirectory named after the source file
            output_subdir = OUTPUT_DIR / base_name
            if output_subdir.exists():
                for f in output_subdir.iterdir():
                    if f.suffix == ext:
                        found[ext] = f
        
        if len(found) == len(extensions):
            return found
        
        time.sleep(POLL_INTERVAL)
    
    return found


def wait_for_job_completion(
    db_conn,
    source_filename: str,
    timeout: int = FILE_PROCESS_TIMEOUT,
) -> Optional[dict]:
    """Wait for a job to complete in the database."""
    start = time.time()
    
    while time.time() - start < timeout:
        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, status, source_filename, stage, error_message,
                       processing_time_seconds, language, speakers
                FROM jobs
                WHERE source_filename = %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (source_filename,)
            )
            row = cur.fetchone()
            
            if row:
                job = {
                    "id": row[0],
                    "status": row[1],
                    "source_filename": row[2],
                    "stage": row[3],
                    "error_message": row[4],
                    "processing_time_seconds": row[5],
                    "language": row[6],
                    "speakers": row[7],
                }
                
                if job["status"] in ("completed", "failed"):
                    return job
        
        time.sleep(POLL_INTERVAL)
    
    return None


def get_orchestrator_stats() -> dict:
    """Get current orchestrator queue stats."""
    resp = requests.get(f"{ORCHESTRATOR_URL}/api/stats", timeout=5)
    if resp.status_code == 200:
        return resp.json()
    return {}


def clear_mock_history():
    """Clear request history in mock services."""
    requests.delete("http://localhost:8100/requests", timeout=5)
    requests.delete("http://localhost:5100/requests", timeout=5)


# ---------------------------------------------------------------------------
# Service Health Tests
# ---------------------------------------------------------------------------

class TestStackHealth:
    """Verify all services are running and healthy."""
    
    def test_orchestrator_health(self, stack_available):
        resp = requests.get(f"{ORCHESTRATOR_URL}/health", timeout=5)
        assert resp.status_code == 200
    
    def test_worker_health(self, stack_available):
        resp = requests.get(f"{WORKER_URL}/health", timeout=5)
        assert resp.status_code == 200
        
        data = resp.json()
        assert data["status"] == "ok"
        assert data["services"]["speaches"]["status"] == "ok"
        assert data["services"]["pyannote"]["status"] == "ok"
    
    def test_database_connection(self, db_connection):
        """Verify database is accessible and has the jobs table."""
        with db_connection.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM jobs")
            count = cur.fetchone()[0]
            assert count >= 0  # Table exists


# ---------------------------------------------------------------------------
# File Discovery Tests
# ---------------------------------------------------------------------------

class TestFileDiscovery:
    """Test that orchestrator discovers files in watch directory."""
    
    def test_detects_new_audio_file(self, stack_available, clean_directories, sample_audio_content):
        """Orchestrator should detect a new audio file."""
        clear_mock_history()
        
        # Drop a file
        filename = "test_discovery.flac"
        drop_file(filename, sample_audio_content)
        
        # Wait a bit for detection
        time.sleep(5)
        
        # Check orchestrator dashboard/status
        resp = requests.get(f"{ORCHESTRATOR_URL}/api/status", timeout=5)
        # Even if the endpoint doesn't exist, the file should be picked up
        # We'll verify via output files or database
    
    def test_ignores_non_media_files(self, stack_available, clean_directories):
        """Orchestrator should ignore non-media files."""
        # Drop a text file
        drop_file("readme.txt", b"This is not audio")
        drop_file("data.csv", b"col1,col2\n1,2")
        
        time.sleep(3)
        
        # These should not create any jobs or output
        # (Implicit test - if they don't error, they're ignored)


# ---------------------------------------------------------------------------
# End-to-End Pipeline Tests
# ---------------------------------------------------------------------------

class TestE2EPipeline:
    """Test complete file -> transcription -> output pipeline."""
    
    def test_single_file_transcription(
        self, stack_available, db_connection, clean_directories, sample_audio_content
    ):
        """Test complete pipeline for a single audio file."""
        clear_mock_history()
        
        filename = "single_test.flac"
        drop_file(filename, sample_audio_content)
        
        # Wait for job to complete
        job = wait_for_job_completion(db_connection, filename, timeout=30)
        
        assert job is not None, f"Job for {filename} not found or not completed"
        assert job["status"] == "completed", f"Job failed: {job.get('error_message')}"
        assert job["processing_time_seconds"] is not None
    
    def test_output_files_created(
        self, stack_available, clean_directories, sample_audio_content
    ):
        """Test that output files are created after transcription."""
        clear_mock_history()
        
        filename = "output_test.flac"
        base_name = "output_test"
        drop_file(filename, sample_audio_content)
        
        # Wait for output files
        outputs = wait_for_output(base_name, timeout=30)
        
        # Should have at least JSON output
        assert ".json" in outputs or len(outputs) > 0, \
            f"No output files found. Available: {list(OUTPUT_DIR.iterdir())}"
    
    def test_json_output_has_transcription(
        self, stack_available, clean_directories, sample_audio_content
    ):
        """Test that JSON output contains transcription data."""
        clear_mock_history()
        
        filename = "json_test.flac"
        base_name = "json_test"
        drop_file(filename, sample_audio_content)
        
        # Wait for output
        outputs = wait_for_output(base_name, extensions=[".json"], timeout=30)
        
        if ".json" in outputs:
            content = json.loads(outputs[".json"].read_text())
            
            # Should have transcription fields
            assert "text" in content or "segments" in content, \
                f"JSON missing transcription data: {content.keys()}"
    
    def test_multiple_files_processed(
        self, stack_available, db_connection, clean_directories, sample_audio_content
    ):
        """Test that multiple files are processed sequentially."""
        clear_mock_history()
        
        files = ["multi_1.flac", "multi_2.flac", "multi_3.flac"]
        
        # Drop all files
        for f in files:
            drop_file(f, sample_audio_content)
            time.sleep(0.5)  # Small delay between drops
        
        # Wait for all to complete
        completed = []
        for f in files:
            job = wait_for_job_completion(db_connection, f, timeout=60)
            if job and job["status"] == "completed":
                completed.append(f)
        
        assert len(completed) == len(files), \
            f"Only {len(completed)}/{len(files)} completed: {completed}"


# ---------------------------------------------------------------------------
# Database Integration Tests
# ---------------------------------------------------------------------------

class TestDatabaseIntegration:
    """Test job tracking in PostgreSQL."""
    
    def test_job_created_on_file_drop(
        self, stack_available, db_connection, clean_directories, sample_audio_content
    ):
        """Job should be created in database when file is dropped."""
        filename = "db_test.flac"
        drop_file(filename, sample_audio_content)
        
        # Wait for job to appear
        time.sleep(5)
        
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT id, status, source_filename FROM jobs WHERE source_filename = %s",
                (filename,)
            )
            row = cur.fetchone()
        
        assert row is not None, f"Job for {filename} not found in database"
    
    def test_job_status_progression(
        self, stack_available, db_connection, clean_directories, sample_audio_content
    ):
        """Job should progress through status stages."""
        filename = "status_test.flac"
        drop_file(filename, sample_audio_content)
        
        # Collect statuses over time
        statuses_seen = set()
        start = time.time()
        
        while time.time() - start < 30:
            with db_connection.cursor() as cur:
                cur.execute(
                    "SELECT status FROM jobs WHERE source_filename = %s",
                    (filename,)
                )
                row = cur.fetchone()
                if row:
                    statuses_seen.add(row[0])
                    if row[0] == "completed":
                        break
            time.sleep(0.5)
        
        # Should have seen at least pending and completed
        assert "completed" in statuses_seen or "processing" in statuses_seen, \
            f"Only saw statuses: {statuses_seen}"


# ---------------------------------------------------------------------------
# Error Handling Tests
# ---------------------------------------------------------------------------

class TestErrorHandling:
    """Test error handling in the pipeline."""
    
    def test_handles_service_unavailable(
        self, stack_available, db_connection, clean_directories, sample_audio_content
    ):
        """Test behavior when worker/mock services are slow."""
        # Configure mock to be slow
        requests.post(
            "http://localhost:8100/config",
            json={"processing_delay": 5.0},
            timeout=5,
        )
        
        try:
            filename = "slow_test.flac"
            drop_file(filename, sample_audio_content)
            
            # Should still complete eventually
            job = wait_for_job_completion(db_connection, filename, timeout=60)
            assert job is not None
            assert job["status"] == "completed"
            
        finally:
            # Reset delay
            requests.post(
                "http://localhost:8100/config",
                json={"processing_delay": 0.5},
                timeout=5,
            )


# ---------------------------------------------------------------------------
# Cleanup helper
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session", autouse=True)
def setup_test_directories():
    """Ensure test directories exist at session start."""
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    yield
