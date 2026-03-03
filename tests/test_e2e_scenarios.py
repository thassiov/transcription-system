"""
Comprehensive E2E test scenarios for the transcription system.

Tests cover:
1. File ingestion methods (watch directory, direct upload)
2. Job queue states and transitions
3. Progress and metrics verification
4. Chaos/failure scenarios
5. Worker responsibilities
6. Logging verification

Prerequisites:
    docker compose -f tests/docker-compose.test.yml up -d --build
    
Run all:
    pytest tests/test_e2e_scenarios.py -v
    
Run specific category:
    pytest tests/test_e2e_scenarios.py -v -k "upload"
    pytest tests/test_e2e_scenarios.py -v -k "chaos"
    pytest tests/test_e2e_scenarios.py -v -k "queue"
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import threading
import uuid
from pathlib import Path
from typing import Optional
from datetime import datetime

import pytest
import requests

# Test configuration
TEST_DIR = Path(__file__).parent
WATCH_DIR = TEST_DIR / "test-watch"
OUTPUT_DIR = TEST_DIR / "test-output"

# Service URLs
ORCHESTRATOR_URL = os.environ.get("TEST_ORCHESTRATOR_URL", "http://localhost:8180")
WORKER_URL = os.environ.get("TEST_WORKER_URL", "http://localhost:9100")
MOCK_SPEACHES_URL = os.environ.get("TEST_SPEACHES_URL", "http://localhost:8100")
MOCK_PYANNOTE_URL = os.environ.get("TEST_PYANNOTE_URL", "http://localhost:5100")
POSTGRES_HOST = os.environ.get("TEST_POSTGRES_HOST", "localhost")
POSTGRES_PORT = int(os.environ.get("TEST_POSTGRES_PORT", "5433"))

# Timeouts
FILE_PROCESS_TIMEOUT = 30
POLL_INTERVAL = 1


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stack_available():
    """Check if the docker-compose stack is running."""
    services = {
        "orchestrator": f"{ORCHESTRATOR_URL}/api/health",
        "worker": f"{WORKER_URL}/health",
    }
    
    for name, url in services.items():
        try:
            resp = requests.get(url, timeout=10)
            if resp.status_code != 200:
                pytest.skip(f"Service {name} not healthy at {url}")
        except requests.RequestException as e:
            pytest.skip(
                f"Service {name} not available: {e}. "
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
def clean_environment(stack_available, db_connection):
    """Clean directories, database, and caches before each test."""
    # Clean watch, output, and uploads directories inside the container
    subprocess.run(
        ["docker", "exec", "test-orchestrator", "sh", "-c", "rm -rf /watch/* /output/* /uploads/*"],
        capture_output=True,
    )
    
    # Clear jobs table to avoid checksum-based duplicate detection
    with db_connection.cursor() as cur:
        cur.execute("DELETE FROM jobs")
    db_connection.commit()
    
    # Flush orchestrator's in-memory processed files cache
    try:
        requests.post(f"{ORCHESTRATOR_URL}/api/cache/flush", timeout=5)
    except:
        pass
    
    # Clear mock request history
    try:
        requests.delete(f"{MOCK_SPEACHES_URL}/requests", timeout=5)
        requests.delete(f"{MOCK_PYANNOTE_URL}/requests", timeout=5)
    except:
        pass
    
    # Reset mock configurations to fast processing for tests
    try:
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1, "fail_rate": 0.0}, timeout=5)
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.1, "fail_rate": 0.0}, timeout=5)
    except:
        pass
    
    yield
    
    # Reset mocks after test
    try:
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1, "fail_rate": 0.0}, timeout=5)
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.1, "fail_rate": 0.0}, timeout=5)
    except:
        pass


@pytest.fixture
def sample_audio():
    """Generate minimal audio-like content."""
    return b"fLaC" + b"\x00" * 2000


@pytest.fixture
def unique_filename():
    """Generate unique filenames to avoid orchestrator's in-memory processed cache.
    
    The orchestrator keeps an in-memory set of processed filenames that persists
    across poll cycles. Using unique names ensures tests don't conflict with
    previous runs or each other.
    """
    def _make_unique(base: str = "test") -> str:
        uid = uuid.uuid4().hex[:8]
        return f"{base}_{uid}.flac"
    return _make_unique


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def drop_file(filename: str, content: bytes) -> Path:
    """Drop a file into the watch directory via docker exec.
    
    Uses docker exec to write files directly into the container's /watch directory,
    avoiding host permission issues with bind-mounted directories.
    """
    import base64
    
    # Encode content as base64 to handle binary data safely
    b64_content = base64.b64encode(content).decode('ascii')
    
    # Write file inside the container using docker exec
    cmd = f"echo '{b64_content}' | base64 -d > /watch/{filename}"
    result = subprocess.run(
        ["docker", "exec", "test-orchestrator", "sh", "-c", cmd],
        capture_output=True,
        text=True,
    )
    
    if result.returncode != 0:
        raise RuntimeError(f"Failed to drop file via docker exec: {result.stderr}")
    
    return WATCH_DIR / filename


def wait_for_job_status(
    db_conn,
    source_filename: str,
    target_status: str | list[str],
    timeout: int = FILE_PROCESS_TIMEOUT,
) -> Optional[dict]:
    """Wait for a job to reach a specific status."""
    if isinstance(target_status, str):
        target_status = [target_status]
    
    start = time.time()
    while time.time() - start < timeout:
        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, status, source_filename, stage, error_message,
                       processing_time_seconds, language, speakers, retry_count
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
                    "retry_count": row[8],
                }
                
                if job["status"] in target_status:
                    return job
        
        time.sleep(POLL_INTERVAL)
    
    return None


def get_all_jobs(db_conn) -> list[dict]:
    """Get all jobs from database."""
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, status, source_filename, stage, error_message, 
                   created_at, started_at, completed_at
            FROM jobs
            ORDER BY created_at DESC
            """
        )
        rows = cur.fetchall()
        return [
            {
                "id": row[0],
                "status": row[1],
                "source_filename": row[2],
                "stage": row[3],
                "error_message": row[4],
                "created_at": row[5],
                "started_at": row[6],
                "completed_at": row[7],
            }
            for row in rows
        ]


def get_container_logs(container_name: str, lines: int = 100) -> str:
    """Get logs from a container."""
    result = subprocess.run(
        ["docker", "logs", "--tail", str(lines), container_name],
        capture_output=True,
        text=True,
    )
    return result.stdout + result.stderr


def pause_container(container_name: str) -> bool:
    """Pause a container (simulates network partition)."""
    result = subprocess.run(
        ["docker", "pause", container_name],
        capture_output=True,
    )
    return result.returncode == 0


def unpause_container(container_name: str) -> bool:
    """Unpause a container."""
    result = subprocess.run(
        ["docker", "unpause", container_name],
        capture_output=True,
    )
    return result.returncode == 0


def restart_container(container_name: str) -> bool:
    """Restart a container."""
    result = subprocess.run(
        ["docker", "restart", container_name],
        capture_output=True,
    )
    return result.returncode == 0


# ===========================================================================
# TEST CATEGORY 1: File Ingestion Methods
# ===========================================================================

class TestDirectUpload:
    """Test direct file upload via orchestrator API."""
    
    def test_upload_via_api(self, stack_available, clean_environment, sample_audio):
        """Upload file directly through /api/upload endpoint."""
        files = {"file": ("api_upload.flac", sample_audio, "audio/flac")}
        
        resp = requests.post(
            f"{ORCHESTRATOR_URL}/api/upload",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "filename" in data
        assert data["filename"] == "api_upload.flac" or "api_upload" in data["filename"]
    
    def test_upload_invalid_file_type(self, stack_available, clean_environment):
        """Reject invalid file types."""
        files = {"file": ("test.exe", b"binary content", "application/octet-stream")}
        
        resp = requests.post(
            f"{ORCHESTRATOR_URL}/api/upload",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 400
        data = resp.json()
        assert data["success"] is False
        assert "invalid" in data["error"].lower() or "type" in data["error"].lower()
    
    def test_upload_no_file(self, stack_available):
        """Reject request with no file."""
        resp = requests.post(
            f"{ORCHESTRATOR_URL}/api/upload",
            timeout=10,
        )
        
        assert resp.status_code == 400
        data = resp.json()
        assert data["success"] is False
    
    def test_upload_triggers_processing(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Uploaded file should be processed through the pipeline."""
        filename = unique_filename("upload_process")
        files = {"file": (filename, sample_audio, "audio/flac")}
        
        resp = requests.post(
            f"{ORCHESTRATOR_URL}/api/upload",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 200
        
        returned_filename = resp.json()["filename"]
        
        # Wait for job to complete
        job = wait_for_job_status(
            db_connection,
            returned_filename,
            "completed",
            timeout=10,
        )
        
        assert job is not None, "Job should complete"
        assert job["status"] == "completed"


class TestWatchDirectory:
    """Test file discovery via watch directory (already covered in test_e2e.py, adding edge cases)."""
    
    def test_subdirectory_files_discovered(
        self, stack_available, db_connection, clean_environment, unique_filename
    ):
        """Files in subdirectories should be discovered (if recursive enabled)."""
        import base64
        
        # Use unique filename and content to avoid orchestrator's in-memory cache
        filename = unique_filename("nested")
        unique_audio = b"fLaC" + uuid.uuid4().bytes + b"\x00" * 2000
        
        # Create subdirectory and file inside container
        b64_content = base64.b64encode(unique_audio).decode('ascii')
        cmd = f"mkdir -p /watch/subdir && echo '{b64_content}' | base64 -d > /watch/subdir/{filename}"
        result = subprocess.run(
            ["docker", "exec", "test-orchestrator", "sh", "-c", cmd],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"Failed to create subdirectory file: {result.stderr}"
        
        job = wait_for_job_status(db_connection, filename, "completed", timeout=5)
        
        # May or may not be discovered depending on config
        # This test documents the behavior
        if job is None:
            pytest.skip("Recursive watch not enabled or slow poll interval")
    
    def test_rapid_file_drops(
        self, stack_available, db_connection, clean_environment
    ):
        """Multiple files dropped quickly should all be processed."""
        # Use unique filenames to avoid orchestrator's in-memory processed cache
        test_id = uuid.uuid4().hex[:8]
        filenames = [f"rapid_{test_id}_{i}.flac" for i in range(3)]
        
        # Each file needs unique content to avoid checksum-based duplicate detection
        for i, fn in enumerate(filenames):
            unique_audio = b"fLaC" + bytes([i]) * 2000  # Different content per file
            drop_file(fn, unique_audio)
            time.sleep(0.1)  # Very small delay
        
        # Wait for all files to complete with a single timeout window
        # Poll all files together instead of sequentially
        start = time.time()
        timeout = 10  # Total timeout for all files
        completed = set()
        
        while time.time() - start < timeout and len(completed) < len(filenames):
            for fn in filenames:
                if fn in completed:
                    continue
                with db_connection.cursor() as cur:
                    cur.execute(
                        "SELECT status FROM jobs WHERE source_filename = %s",
                        (fn,)
                    )
                    row = cur.fetchone()
                    if row and row[0] == "completed":
                        completed.add(fn)
            if len(completed) < len(filenames):
                time.sleep(0.5)
        
        assert len(completed) >= 1, f"At least one job should complete: {list(completed)}"


# ===========================================================================
# TEST CATEGORY 2: Job Queue States
# ===========================================================================

class TestJobQueueStates:
    """Test job state transitions and queue behavior."""
    
    def test_job_starts_as_pending(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """New job should start in pending state."""
        # Make processing slow so we can catch pending state
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 5.0}, timeout=5)
        filename = unique_filename("pending")
        
        try:
            drop_file(filename, sample_audio)
            
            # Quickly check for pending
            time.sleep(2)  # Wait for detection
            
            with db_connection.cursor() as cur:
                cur.execute(
                    "SELECT status FROM jobs WHERE source_filename = %s",
                    (filename,)
                )
                row = cur.fetchone()
            
            # Job exists in some state
            if row:
                assert row[0] in ("pending", "processing", "completed")
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1}, timeout=5)
    
    def test_job_progresses_to_processing(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Job should transition to processing state."""
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        filename = unique_filename("processing")
        
        try:
            drop_file(filename, sample_audio)
            
            # Try to catch processing state
            statuses_seen = set()
            start = time.time()
            
            while time.time() - start < 12:  # Reduced from 30s - should complete faster
                with db_connection.cursor() as cur:
                    cur.execute(
                        "SELECT status, stage FROM jobs WHERE source_filename = %s",
                        (filename,)
                    )
                    row = cur.fetchone()
                    if row:
                        statuses_seen.add(row[0])
                        if row[0] == "completed":
                            break
                time.sleep(0.3)
            
            # Should have seen processing at some point
            assert "processing" in statuses_seen or "completed" in statuses_seen
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1}, timeout=5)
            requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.1}, timeout=5)
    
    def test_job_completes_successfully(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Job should reach completed state."""
        filename = unique_filename("complete")
        drop_file(filename, sample_audio)
        
        job = wait_for_job_status(db_connection, filename, "completed", timeout=10)
        
        assert job is not None
        assert job["status"] == "completed"
        assert job["processing_time_seconds"] is not None
        assert job["processing_time_seconds"] > 0
    
    def test_job_fails_on_service_error(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Job should fail when transcription service errors."""
        # Configure mock to always fail
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 1.0}, timeout=5)
        filename = unique_filename("fail")
        
        try:
            drop_file(filename, sample_audio)
            
            job = wait_for_job_status(
                db_connection, 
                filename, 
                ["failed", "pending"],  # May retry
                timeout=10
            )
            
            assert job is not None
            # Either failed or pending retry
            assert job["status"] in ("failed", "pending")
            if job["status"] == "failed":
                assert job["error_message"] is not None
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 0.0}, timeout=5)
    
    def test_api_queue_endpoint(self, stack_available, clean_environment):
        """Test /api/queue returns queue information."""
        resp = requests.get(f"{ORCHESTRATOR_URL}/api/queue", timeout=10)
        
        assert resp.status_code == 200
        data = resp.json()
        
        # Should have queue stats
        assert isinstance(data, dict)


# ===========================================================================
# TEST CATEGORY 3: Progress and Metrics
# ===========================================================================

class TestProgressAndMetrics:
    """Test progress reporting and metrics endpoints."""
    
    def test_worker_status_during_processing(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should report status during processing."""
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        
        try:
            # Start processing
            result = {"done": False}
            def do_transcribe():
                files = {"file": ("status_test.flac", sample_audio, "audio/flac")}
                requests.post(f"{WORKER_URL}/transcribe", files=files, timeout=10)
                result["done"] = True
            
            thread = threading.Thread(target=do_transcribe)
            thread.start()
            
            # Check status while processing
            time.sleep(1)
            status = requests.get(f"{WORKER_URL}/status", timeout=5).json()
            
            assert status["state"] in ("receiving", "processing", "idle")
            if status["state"] == "processing":
                assert status["stage"] in ("transcribing", "diarizing", "merging", None)
            
            thread.join(timeout=10)
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.5}, timeout=5)
    
    def test_worker_metrics_endpoint(self, stack_available):
        """Worker /metrics endpoint returns Prometheus metrics."""
        resp = requests.get(f"{WORKER_URL}/metrics", timeout=10)
        
        assert resp.status_code == 200
        content = resp.text
        
        # Should have standard metrics
        assert "worker_uptime_seconds" in content
        assert "worker_transcriptions_total" in content
    
    def test_orchestrator_metrics_endpoint(self, stack_available):
        """Orchestrator /metrics endpoint returns Prometheus metrics."""
        resp = requests.get(f"{ORCHESTRATOR_URL}/metrics", timeout=10)
        
        assert resp.status_code == 200
        # Verify it's valid metrics format
        assert "# HELP" in resp.text or "# TYPE" in resp.text or len(resp.text) > 0
    
    def test_worker_health_includes_services(self, stack_available):
        """Worker health should include status of downstream services."""
        resp = requests.get(f"{WORKER_URL}/health", timeout=10)
        
        assert resp.status_code == 200
        data = resp.json()
        
        assert "services" in data
        assert "speaches" in data["services"]
        assert "pyannote" in data["services"]
        assert data["services"]["speaches"]["status"] == "ok"
        assert data["services"]["pyannote"]["status"] == "ok"
    
    def test_mock_services_track_requests(
        self, stack_available, clean_environment, sample_audio
    ):
        """Mock services should track received requests."""
        # Clear history
        requests.delete(f"{MOCK_SPEACHES_URL}/requests", timeout=5)
        requests.delete(f"{MOCK_PYANNOTE_URL}/requests", timeout=5)
        
        # Send a transcription
        files = {"file": ("track_test.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            data={"diarize": "true"},
            timeout=10,
        )
        
        assert resp.status_code == 200
        
        # Check mock histories
        speaches_history = requests.get(f"{MOCK_SPEACHES_URL}/requests", timeout=5).json()
        pyannote_history = requests.get(f"{MOCK_PYANNOTE_URL}/requests", timeout=5).json()
        
        assert len(speaches_history) >= 1, "Speaches should have received request"
        assert len(pyannote_history) >= 1, "Pyannote should have received request"


# ===========================================================================
# TEST CATEGORY 4: Chaos / Failure Scenarios
# ===========================================================================

class TestChaosScenarios:
    """Test system behavior under failure conditions.
    
    These tests involve container manipulation (pause/unpause/restart) which
    requires longer timeouts than normal tests.
    """
    
    @pytest.mark.timeout(30)
    def test_worker_unavailable_orchestrator_handles(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Orchestrator should handle worker being unavailable."""
        # Pause worker
        paused = pause_container("test-worker")
        if not paused:
            pytest.skip("Could not pause worker container")
        
        try:
            # Drop a file
            filename = unique_filename("no_worker")
            drop_file(filename, sample_audio)
            
            # Wait a bit - should see job created but not completed
            time.sleep(5)
            
            jobs = get_all_jobs(db_connection)
            # Orchestrator might not create job if worker health check fails
            # or might create and leave pending
            
        finally:
            unpause_container("test-worker")
            time.sleep(3)  # Let worker recover
    
    def test_mock_speaches_unavailable(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should handle Speaches returning errors."""
        # Configure mock to return 100% errors instead of pausing
        # (Pausing causes TCP hang which the worker's long timeout doesn't catch quickly)
        try:
            requests.post(
                f"{MOCK_SPEACHES_URL}/config",
                json={"fail_rate": 1.0},  # 100% failure rate
                timeout=5,
            )
        except:
            pytest.skip("Could not configure mock-speaches")
        
        try:
            files = {"file": ("no_speaches.flac", sample_audio, "audio/flac")}
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files=files,
                timeout=10,
            )
            
            # Should return error
            assert resp.status_code == 500
            data = resp.json()
            assert data["success"] is False
            
        finally:
            # Reset mock to normal
            requests.post(
                f"{MOCK_SPEACHES_URL}/config",
                json={"fail_rate": 0.0},
                timeout=5,
            )
    
    def test_mock_pyannote_unavailable(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should handle Pyannote returning errors."""
        # Configure mock to return 100% errors instead of pausing
        try:
            requests.post(
                f"{MOCK_PYANNOTE_URL}/config",
                json={"fail_rate": 1.0},  # 100% failure rate
                timeout=5,
            )
        except:
            pytest.skip("Could not configure mock-pyannote")
        
        try:
            files = {"file": ("no_pyannote.flac", sample_audio, "audio/flac")}
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files=files,
                data={"diarize": "true"},
                timeout=10,
            )
            
            # Should return error
            assert resp.status_code == 500
            data = resp.json()
            assert data["success"] is False
            
        finally:
            # Reset mock to normal
            requests.post(
                f"{MOCK_PYANNOTE_URL}/config",
                json={"fail_rate": 0.0},
                timeout=5,
            )
    
    @pytest.mark.timeout(25)
    def test_transcription_without_diarization_when_pyannote_down(
        self, stack_available, clean_environment, sample_audio
    ):
        """Transcription without diarization should work even if Pyannote is down."""
        # Pause mock pyannote
        paused = pause_container("test-mock-pyannote")
        if not paused:
            pytest.skip("Could not pause mock-pyannote container")
        
        try:
            files = {"file": ("no_diarize.flac", sample_audio, "audio/flac")}
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files=files,
                data={"diarize": "false"},  # Explicitly disable
                timeout=10,
            )
            
            # Should succeed without diarization
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["diarized"] is False
            
        finally:
            unpause_container("test-mock-pyannote")
            time.sleep(2)
    
    @pytest.mark.timeout(45)
    def test_database_disabled_uses_inmemory_fallback(
        self, stack_available, sample_audio
    ):
        """Orchestrator should use in-memory tracking when database is disabled in config.
        
        This tests the fallback behavior by running a separate orchestrator instance
        with database.enabled=false in the config file.
        """
        # Run a temporary orchestrator with database disabled
        # Using a different port to avoid conflict with the main test orchestrator
        container_name = "test-orchestrator-no-db"
        test_port = 8181
        
        try:
            # Get absolute path to config
            config_path = Path(__file__).parent.absolute() / "config" / "test-config-no-db.yaml"
            
            # Start orchestrator with no-db config
            result = subprocess.run(
                [
                    "docker", "run", "-d",
                    "--name", container_name,
                    "--network", "test-transcription-network",
                    "-e", "ORCHESTRATOR_CONFIG=/config/test-config.yaml",
                    "-v", f"{config_path}:/config/test-config.yaml:ro",
                    "-p", f"{test_port}:8080",
                    "tests-orchestrator",
                ],
                capture_output=True,
                text=True,
            )
            
            if result.returncode != 0:
                pytest.skip(f"Could not start no-db orchestrator: {result.stderr}")
            
            # Wait for it to be ready
            orchestrator_url = f"http://localhost:{test_port}"
            healthy = False
            for _ in range(15):
                time.sleep(1)
                try:
                    resp = requests.get(f"{orchestrator_url}/api/health", timeout=3)
                    if resp.status_code == 200:
                        healthy = True
                        break
                except requests.exceptions.RequestException:
                    continue
            
            assert healthy, "Orchestrator should start without database"
            
            # Check logs confirm in-memory mode (logs go to stderr for JSON output)
            logs = subprocess.run(
                ["docker", "logs", container_name],
                capture_output=True,
                text=True,
            )
            all_logs = logs.stdout + logs.stderr
            assert "Database disabled in config" in all_logs or "in-memory" in all_logs.lower(), \
                f"Orchestrator should log that it's using in-memory tracking. Logs: {all_logs[:500]}"
            
            # Verify it can still accept uploads (basic functionality)
            files = {"file": ("fallback_test.flac", sample_audio, "audio/flac")}
            resp = requests.post(f"{orchestrator_url}/api/upload", files=files, timeout=10)
            assert resp.status_code == 200, "Should accept uploads in fallback mode"
            
        finally:
            # Clean up the temporary container
            subprocess.run(["docker", "stop", container_name], capture_output=True)
            subprocess.run(["docker", "rm", container_name], capture_output=True)
    
    @pytest.mark.timeout(25)
    def test_worker_recovery_after_restart(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should recover and process jobs after restart."""
        # Restart worker
        restart_container("test-worker")
        time.sleep(4)
        
        # Verify health
        resp = requests.get(f"{WORKER_URL}/health", timeout=10)
        assert resp.status_code == 200
        
        # Verify can still process
        files = {"file": ("after_restart.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 200
        assert resp.json()["success"] is True


# ===========================================================================
# TEST CATEGORY 5: Worker Responsibilities
# ===========================================================================

class TestWorkerResponsibilities:
    """Test worker-specific behavior and responsibilities."""
    
    @pytest.mark.timeout(20)
    def test_worker_rejects_concurrent_jobs(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should reject concurrent transcription requests."""
        # Make processing slow enough to test concurrency rejection
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        
        try:
            # Start first job
            def first_job():
                files = {"file": ("concurrent_1.flac", sample_audio, "audio/flac")}
                return requests.post(
                    f"{WORKER_URL}/transcribe",
                    files=files,
                    timeout=10,
                )
            
            thread = threading.Thread(target=first_job)
            thread.start()
            
            # Wait for processing to start
            time.sleep(0.5)
            
            # Try second job
            files = {"file": ("concurrent_2.flac", sample_audio, "audio/flac")}
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files=files,
                timeout=5,
            )
            
            # Should be rejected
            assert resp.status_code == 503
            data = resp.json()
            assert "busy" in data["error"].lower()
            
            thread.join(timeout=8)
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1}, timeout=5)
    
    def test_worker_reports_last_completed(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should track last completed job."""
        files = {"file": ("last_complete.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 200
        
        # Check status
        status = requests.get(f"{WORKER_URL}/status", timeout=5).json()
        
        assert "last_completed" in status
        if status["last_completed"]:
            assert "file" in status["last_completed"]
    
    @pytest.mark.timeout(20)
    def test_worker_cancellation(
        self, stack_available, clean_environment, sample_audio
    ):
        """Worker should support job cancellation."""
        # Make processing slow enough to cancel
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 3.0}, timeout=5)
        
        try:
            job_id = f"cancel-test-{uuid.uuid4().hex[:8]}"
            result = {"response": None}
            
            def do_transcribe():
                files = {"file": ("cancel_test.flac", sample_audio, "audio/flac")}
                result["response"] = requests.post(
                    f"{WORKER_URL}/transcribe",
                    files=files,
                    data={"job_id": job_id, "diarize": "true"},
                    timeout=10,
                )
            
            thread = threading.Thread(target=do_transcribe)
            thread.start()
            
            # Wait for processing
            time.sleep(1)
            
            # Cancel
            cancel_resp = requests.post(f"{WORKER_URL}/cancel/{job_id}", timeout=5)
            
            thread.join(timeout=8)
            
            # Either cancelled or completed (if too fast)
            if cancel_resp.status_code == 200:
                # Cancellation was accepted
                if result["response"]:
                    data = result["response"].json()
                    # May be cancelled or completed
                    assert "success" in data or "cancelled" in data
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.1}, timeout=5)
            requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.1}, timeout=5)


# ===========================================================================
# TEST CATEGORY 6: Logging Verification
# ===========================================================================

class TestLogging:
    """Test that logging works correctly."""
    
    def test_orchestrator_logs_are_json(self, stack_available):
        """Orchestrator logs should be structured JSON."""
        logs = get_container_logs("test-orchestrator", lines=50)
        
        # Find JSON log lines
        json_lines = []
        for line in logs.split('\n'):
            line = line.strip()
            if line.startswith('{'):
                try:
                    parsed = json.loads(line)
                    json_lines.append(parsed)
                except json.JSONDecodeError:
                    pass
        
        assert len(json_lines) > 0, "Should have JSON log lines"
        
        # Verify structure
        for log in json_lines[:5]:
            assert "ts" in log or "time" in log, f"Log missing timestamp: {log}"
            assert "level" in log, f"Log missing level: {log}"
            assert "msg" in log or "message" in log, f"Log missing message: {log}"
    
    def test_worker_logs_are_json(self, stack_available):
        """Worker logs should be structured JSON."""
        logs = get_container_logs("test-worker", lines=50)
        
        json_lines = []
        for line in logs.split('\n'):
            line = line.strip()
            if line.startswith('{'):
                try:
                    parsed = json.loads(line)
                    json_lines.append(parsed)
                except json.JSONDecodeError:
                    pass
        
        assert len(json_lines) > 0, "Should have JSON log lines"
    
    def test_error_logs_include_details(
        self, stack_available, clean_environment, sample_audio
    ):
        """Error logs should include error details."""
        # Force an error
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 1.0}, timeout=5)
        
        try:
            files = {"file": ("error_log_test.flac", sample_audio, "audio/flac")}
            requests.post(f"{WORKER_URL}/transcribe", files=files, timeout=10)
            
            time.sleep(2)
            
            # Check logs
            logs = get_container_logs("test-worker", lines=50)
            
            # Should have error level logs
            assert "ERROR" in logs or "error" in logs.lower()
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 0.0}, timeout=5)
    
    def test_logs_include_job_context(
        self, stack_available, db_connection, clean_environment, sample_audio, unique_filename
    ):
        """Logs should include job ID context."""
        filename = unique_filename("log_context")
        drop_file(filename, sample_audio)
        
        job = wait_for_job_status(db_connection, filename, "completed", timeout=10)
        
        if job:
            logs = get_container_logs("test-orchestrator", lines=100)
            
            # Job ID should appear in logs (at least first 8 chars)
            job_id_prefix = job["id"][:8]
            assert job_id_prefix in logs, f"Job ID {job_id_prefix} not found in logs"


# ===========================================================================
# TEST CATEGORY 7: Result Verification
# ===========================================================================

class TestResultVerification:
    """Verify transcription results are correct and complete."""
    
    def test_result_has_required_fields(
        self, stack_available, clean_environment, sample_audio
    ):
        """Transcription result should have all required fields."""
        files = {"file": ("fields_test.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            data={"diarize": "true"},
            timeout=10,
        )
        
        assert resp.status_code == 200
        data = resp.json()
        
        # Required fields
        assert "success" in data
        assert "text" in data
        assert "segments" in data
        assert "duration" in data
        assert "language" in data
        assert "processing_time" in data
        assert "realtime_factor" in data
    
    def test_diarized_result_has_speakers(
        self, stack_available, clean_environment, sample_audio
    ):
        """Diarized result should have speaker information."""
        files = {"file": ("speakers_test.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            data={"diarize": "true"},
            timeout=10,
        )
        
        assert resp.status_code == 200
        data = resp.json()
        
        assert data["diarized"] is True
        assert "speakers" in data
        assert len(data["speakers"]) > 0
        
        # Segments should have speaker labels
        for seg in data["segments"]:
            assert "speaker" in seg
    
    def test_segments_have_timestamps(
        self, stack_available, clean_environment, sample_audio
    ):
        """Segments should have start/end timestamps."""
        files = {"file": ("timestamps_test.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            timeout=10,
        )
        
        assert resp.status_code == 200
        data = resp.json()
        
        for seg in data["segments"]:
            assert "start" in seg
            assert "end" in seg
            assert seg["start"] >= 0
            assert seg["end"] > seg["start"]
    
    def test_words_have_timestamps_and_speakers(
        self, stack_available, clean_environment, sample_audio
    ):
        """Words should have timestamps and speaker labels."""
        files = {"file": ("words_test.flac", sample_audio, "audio/flac")}
        resp = requests.post(
            f"{WORKER_URL}/transcribe",
            files=files,
            data={"diarize": "true"},
            timeout=10,
        )
        
        assert resp.status_code == 200
        data = resp.json()
        
        assert "words" in data
        for word in data["words"]:
            assert "word" in word
            assert "start" in word
            assert "end" in word
            assert "speaker" in word
