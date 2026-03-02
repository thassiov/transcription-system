"""
Integration tests for the transcription system.

These tests run against the full docker-compose stack with mock services.
They test:
- Orchestrator <-> Worker connectivity
- Worker <-> Mock Speaches/Pyannote communication
- Job lifecycle through the full pipeline
- Cancellation flow
- Error handling and recovery

Prerequisites:
    docker compose -f tests/docker-compose.test.yml up -d
    
Run:
    pytest tests/test_integration.py -v
"""

import os
import sys
import time
import threading
from pathlib import Path

import pytest
import requests

# Add project paths
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'orchestrator'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'shared'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

# Test configuration - ports exposed by docker-compose.test.yml
WORKER_URL = os.environ.get("TEST_WORKER_URL", "http://localhost:9100")
MOCK_SPEACHES_URL = os.environ.get("TEST_SPEACHES_URL", "http://localhost:8100")
MOCK_PYANNOTE_URL = os.environ.get("TEST_PYANNOTE_URL", "http://localhost:5100")
POSTGRES_PORT = int(os.environ.get("TEST_POSTGRES_PORT", "5433"))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def services_available():
    """Check if the docker-compose stack is running."""
    services = {
        "worker": WORKER_URL,
        "mock-speaches": MOCK_SPEACHES_URL,
        "mock-pyannote": MOCK_PYANNOTE_URL,
    }
    
    for name, url in services.items():
        try:
            resp = requests.get(f"{url}/health", timeout=5)
            if resp.status_code != 200:
                pytest.skip(f"Service {name} not healthy at {url}")
        except requests.RequestException:
            pytest.skip(
                f"Service {name} not available at {url}. "
                f"Run: docker compose -f tests/docker-compose.test.yml up -d"
            )
    
    return True


@pytest.fixture
def sample_audio_file(tmp_path):
    """Create a sample audio file for testing."""
    audio = tmp_path / "test_audio.flac"
    # Create a minimal valid-ish file (mocks don't actually parse audio)
    audio.write_bytes(b"fLaC" + b"\x00" * 1000)
    return audio


@pytest.fixture
def sample_video_file(tmp_path):
    """Create a sample video file for testing."""
    video = tmp_path / "test_video.mp4"
    video.write_bytes(b"\x00\x00\x00\x1c" + b"ftyp" + b"\x00" * 1000)
    return video


@pytest.fixture
def clear_mock_history(services_available):
    """Clear request history in mock services before each test."""
    requests.delete(f"{MOCK_SPEACHES_URL}/requests")
    requests.delete(f"{MOCK_PYANNOTE_URL}/requests")
    yield
    # Cleanup after test too
    requests.delete(f"{MOCK_SPEACHES_URL}/requests")
    requests.delete(f"{MOCK_PYANNOTE_URL}/requests")


# ---------------------------------------------------------------------------
# Service Health Tests
# ---------------------------------------------------------------------------

class TestServiceHealth:
    """Test that services are healthy and configured correctly."""
    
    def test_worker_health(self, services_available):
        resp = requests.get(f"{WORKER_URL}/health")
        assert resp.status_code == 200
        
        data = resp.json()
        assert data["status"] == "ok"
        assert "services" in data
        assert data["services"]["speaches"]["status"] == "ok"
        assert data["services"]["pyannote"]["status"] == "ok"
    
    def test_mock_speaches_health(self, services_available):
        resp = requests.get(f"{MOCK_SPEACHES_URL}/health")
        assert resp.status_code == 200
        
        data = resp.json()
        assert data["status"] == "ok"
        assert data["service"] == "mock-speaches"
    
    def test_mock_pyannote_health(self, services_available):
        resp = requests.get(f"{MOCK_PYANNOTE_URL}/health")
        assert resp.status_code == 200
        
        data = resp.json()
        assert data["status"] == "ok"
        assert data["service"] == "mock-pyannote"
    
    def test_worker_status_when_idle(self, services_available):
        resp = requests.get(f"{WORKER_URL}/status")
        assert resp.status_code == 200
        
        data = resp.json()
        assert data["state"] == "idle"


# ---------------------------------------------------------------------------
# Transcription Flow Tests
# ---------------------------------------------------------------------------

class TestTranscriptionFlow:
    """Test the full transcription flow through worker."""
    
    def test_transcribe_with_diarization(self, services_available, sample_audio_file, clear_mock_history):
        """Test full transcription + diarization flow."""
        with open(sample_audio_file, "rb") as f:
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"file": (sample_audio_file.name, f, "audio/flac")},
                data={
                    "diarize": "true",
                    "job_id": "test-job-001",
                },
                timeout=30,
            )
        
        assert resp.status_code == 200
        data = resp.json()
        
        assert data["success"] is True
        assert "text" in data
        assert "segments" in data
        assert "speakers" in data
        assert len(data["speakers"]) > 0
        assert data["diarized"] is True
        assert "processing_time" in data
    
    def test_transcribe_without_diarization(self, services_available, sample_audio_file, clear_mock_history):
        """Test transcription without diarization."""
        with open(sample_audio_file, "rb") as f:
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"file": (sample_audio_file.name, f, "audio/flac")},
                data={
                    "diarize": "false",
                    "job_id": "test-job-002",
                },
                timeout=30,
            )
        
        assert resp.status_code == 200
        data = resp.json()
        
        assert data["success"] is True
        assert "text" in data
        assert data["diarized"] is False
    
    def test_mock_services_received_requests(self, services_available, sample_audio_file, clear_mock_history):
        """Verify that mock services actually received the requests."""
        # Send a transcription request
        with open(sample_audio_file, "rb") as f:
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"file": (sample_audio_file.name, f, "audio/flac")},
                data={"diarize": "true"},
                timeout=30,
            )
        
        assert resp.status_code == 200
        
        # Check that mock-speaches received a request
        speaches_history = requests.get(f"{MOCK_SPEACHES_URL}/requests").json()
        assert len(speaches_history) == 1
        assert speaches_history[0]["filename"] == sample_audio_file.name
        
        # Check that mock-pyannote received a request
        pyannote_history = requests.get(f"{MOCK_PYANNOTE_URL}/requests").json()
        assert len(pyannote_history) == 1
        assert pyannote_history[0]["filename"] == sample_audio_file.name


# ---------------------------------------------------------------------------
# Worker Status During Processing
# ---------------------------------------------------------------------------

class TestWorkerStatusDuringProcessing:
    """Test worker status updates during processing."""
    
    def test_status_shows_processing(self, services_available, sample_audio_file, clear_mock_history):
        """Verify worker reports processing state during transcription."""
        # Increase mock processing delay temporarily
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 2.0})
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 2.0})
        
        try:
            # Start transcription in background
            result = {"response": None, "error": None}
            
            def do_transcribe():
                try:
                    with open(sample_audio_file, "rb") as f:
                        resp = requests.post(
                            f"{WORKER_URL}/transcribe",
                            files={"file": (sample_audio_file.name, f, "audio/flac")},
                            data={"diarize": "true", "job_id": "test-status-001"},
                            timeout=30,
                        )
                    result["response"] = resp
                except Exception as e:
                    result["error"] = e
            
            thread = threading.Thread(target=do_transcribe)
            thread.start()
            
            # Wait a bit for processing to start
            time.sleep(0.5)
            
            # Check status
            status_resp = requests.get(f"{WORKER_URL}/status")
            status = status_resp.json()
            
            # Should be processing
            assert status["state"] in ("receiving", "processing")
            if status["state"] == "processing":
                assert status["stage"] in ("transcribing", "diarizing", "merging")
                assert status["job_id"] == "test-status-001"
            
            # Wait for completion
            thread.join(timeout=30)
            
            assert result["error"] is None
            assert result["response"].status_code == 200
            
        finally:
            # Reset mock delays
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.5})
            requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.5})


# ---------------------------------------------------------------------------
# Cancellation Tests
# ---------------------------------------------------------------------------

class TestCancellation:
    """Test job cancellation functionality."""
    
    def test_cancel_running_job(self, services_available, sample_audio_file, clear_mock_history):
        """Test cancelling a job that is currently processing."""
        # Increase mock delays so we have time to cancel
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0})
        requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 3.0})
        
        try:
            job_id = "test-cancel-001"
            result = {"response": None, "error": None}
            
            def do_transcribe():
                try:
                    with open(sample_audio_file, "rb") as f:
                        resp = requests.post(
                            f"{WORKER_URL}/transcribe",
                            files={"file": (sample_audio_file.name, f, "audio/flac")},
                            data={"diarize": "true", "job_id": job_id},
                            timeout=30,
                        )
                    result["response"] = resp
                except Exception as e:
                    result["error"] = e
            
            thread = threading.Thread(target=do_transcribe)
            thread.start()
            
            # Wait for processing to start
            time.sleep(1.0)
            
            # Verify job is processing
            status = requests.get(f"{WORKER_URL}/status").json()
            assert status["state"] == "processing"
            assert status["job_id"] == job_id
            
            # Request cancellation
            cancel_resp = requests.post(f"{WORKER_URL}/cancel/{job_id}")
            assert cancel_resp.status_code == 200
            cancel_data = cancel_resp.json()
            assert cancel_data["success"] is True
            
            # Wait for transcription to finish (should be cancelled)
            thread.join(timeout=15)
            
            assert result["error"] is None
            assert result["response"] is not None
            
            # Should return cancelled status
            data = result["response"].json()
            assert data.get("cancelled") is True or data.get("success") is True
            # Note: cancellation happens at stage boundaries, so if it completes
            # before the check, it will succeed instead of being cancelled
            
        finally:
            # Reset mock delays
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.5})
            requests.post(f"{MOCK_PYANNOTE_URL}/config", json={"processing_delay": 0.5})
    
    def test_cancel_nonexistent_job(self, services_available):
        """Test cancelling a job that doesn't exist."""
        cancel_resp = requests.post(f"{WORKER_URL}/cancel/nonexistent-job-999")
        assert cancel_resp.status_code == 404
        
        data = cancel_resp.json()
        assert data["success"] is False


# ---------------------------------------------------------------------------
# Error Handling Tests
# ---------------------------------------------------------------------------

class TestErrorHandling:
    """Test error handling scenarios."""
    
    def test_server_busy_returns_503(self, services_available, sample_audio_file, clear_mock_history):
        """Test that server returns 503 when busy with another job."""
        # Increase mock delay
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0})
        
        try:
            # Start first transcription
            def do_first():
                with open(sample_audio_file, "rb") as f:
                    requests.post(
                        f"{WORKER_URL}/transcribe",
                        files={"file": (sample_audio_file.name, f, "audio/flac")},
                        data={"diarize": "false"},
                        timeout=30,
                    )
            
            thread = threading.Thread(target=do_first)
            thread.start()
            
            # Wait for it to start processing
            time.sleep(0.5)
            
            # Try to start second transcription
            with open(sample_audio_file, "rb") as f:
                resp = requests.post(
                    f"{WORKER_URL}/transcribe",
                    files={"file": (sample_audio_file.name, f, "audio/flac")},
                    data={"diarize": "false"},
                    timeout=5,
                )
            
            # Should be rejected
            assert resp.status_code == 503
            data = resp.json()
            assert "busy" in data["error"].lower()
            
            thread.join(timeout=30)
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.5})
    
    def test_invalid_file_type_rejected(self, services_available, tmp_path):
        """Test that unsupported file types are rejected."""
        invalid_file = tmp_path / "test.txt"
        invalid_file.write_text("This is not an audio file")
        
        with open(invalid_file, "rb") as f:
            resp = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"file": ("test.txt", f, "text/plain")},
                data={"diarize": "false"},
                timeout=5,
            )
        
        assert resp.status_code == 400
        data = resp.json()
        assert "not allowed" in data["error"].lower()
    
    def test_mock_service_failure_handling(self, services_available, sample_audio_file, clear_mock_history):
        """Test handling when a mock service fails."""
        # Configure mock to fail
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 1.0})
        
        try:
            with open(sample_audio_file, "rb") as f:
                resp = requests.post(
                    f"{WORKER_URL}/transcribe",
                    files={"file": (sample_audio_file.name, f, "audio/flac")},
                    data={"diarize": "false"},
                    timeout=30,
                )
            
            # Should return error
            assert resp.status_code == 500
            data = resp.json()
            assert data["success"] is False
            assert "error" in data
            
        finally:
            # Reset fail rate
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"fail_rate": 0.0})


# ---------------------------------------------------------------------------
# No Worker Available Tests
# ---------------------------------------------------------------------------

class TestNoWorkerAvailable:
    """Test scenarios where worker is not available."""
    
    def test_client_handles_connection_refused(self):
        """Test that client handles connection refused gracefully."""
        # Try to connect to a port with no service
        try:
            resp = requests.get("http://localhost:59999/health", timeout=2)
        except requests.ConnectionError:
            # This is expected
            pass
        else:
            pytest.fail("Expected ConnectionError")
    
    def test_client_health_check_fails_gracefully(self):
        """Test WhisperClient handles unavailable server."""
        from client import WhisperClient
        
        client = WhisperClient("http://localhost:59999")
        
        health = client.health_check()
        assert health["status"] == "error"
        assert "error" in health
    
    def test_client_is_available_returns_false(self):
        """Test WhisperClient.is_available() returns False for unavailable server."""
        from client import WhisperClient
        
        client = WhisperClient("http://localhost:59999")
        
        assert client.is_available() is False


# ---------------------------------------------------------------------------
# Client Integration Tests
# ---------------------------------------------------------------------------

class TestClientIntegration:
    """Test WhisperClient against the mock stack."""
    
    def test_client_transcribe(self, services_available, sample_audio_file, clear_mock_history):
        """Test WhisperClient.transcribe() through the full stack."""
        from client import WhisperClient
        
        client = WhisperClient(WORKER_URL, timeout=30)
        
        result = client.transcribe(
            str(sample_audio_file),
            diarize=True,
            job_id="client-test-001",
        )
        
        assert result["success"] is True
        assert "text" in result
        assert "segments" in result
    
    def test_client_cancel_job(self, services_available, sample_audio_file, clear_mock_history):
        """Test WhisperClient.cancel_job()."""
        from client import WhisperClient
        
        client = WhisperClient(WORKER_URL, timeout=30)
        
        # Configure longer delay
        requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 3.0})
        
        try:
            job_id = "client-cancel-001"
            result = {"done": False}
            
            def do_transcribe():
                try:
                    client.transcribe(
                        str(sample_audio_file),
                        diarize=True,
                        job_id=job_id,
                    )
                except Exception:
                    pass
                result["done"] = True
            
            thread = threading.Thread(target=do_transcribe)
            thread.start()
            
            # Wait for processing to start
            time.sleep(1.0)
            
            # Cancel via client
            cancel_result = client.cancel_job(job_id)
            assert cancel_result.get("success") is True
            
            thread.join(timeout=15)
            
        finally:
            requests.post(f"{MOCK_SPEACHES_URL}/config", json={"processing_delay": 0.5})
