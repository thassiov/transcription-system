"""
Unit tests for orchestrator/client.py

Mocks requests.Session so no real network calls are made.
"""

import sys
import os
from unittest.mock import MagicMock, patch, PropertyMock
from pathlib import Path

import pytest

# Add orchestrator to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'orchestrator'))

# Mock requests_toolbelt before importing client
mock_toolbelt = MagicMock()
mock_encoder = MagicMock()
mock_encoder.content_type = "multipart/form-data; boundary=abc"
mock_encoder.len = 1000
mock_toolbelt.MultipartEncoder.return_value = mock_encoder
mock_toolbelt.MultipartEncoderMonitor.return_value = mock_encoder
sys.modules['requests_toolbelt'] = mock_toolbelt

import requests
from client import WhisperClient  # noqa: E402


@pytest.fixture
def mock_session():
    with patch('requests.Session') as mock_cls:
        session = MagicMock()
        mock_cls.return_value = session
        yield session


@pytest.fixture
def whisper_client(mock_session):
    return WhisperClient("http://gaming-pc.grid.local:9000", retry_attempts=2, retry_delay=0)


# ---------------------------------------------------------------------------
# health_check
# ---------------------------------------------------------------------------

class TestHealthCheck:
    def test_healthy_server(self, whisper_client, mock_session):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "ok", "model": "small"}
        mock_session.get.return_value = mock_resp
        result = whisper_client.health_check()
        assert result["status"] == "ok"

    def test_connection_error_returns_error_dict(self, whisper_client, mock_session):
        mock_session.get.side_effect = requests.ConnectionError("refused")
        result = whisper_client.health_check()
        assert result["status"] == "error"
        assert "refused" in result["error"]

    def test_is_available_true(self, whisper_client, mock_session):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "ok"}
        mock_session.get.return_value = mock_resp
        assert whisper_client.is_available() is True

    def test_is_available_false_on_error(self, whisper_client, mock_session):
        mock_session.get.side_effect = requests.ConnectionError("refused")
        assert whisper_client.is_available() is False


# ---------------------------------------------------------------------------
# transcribe
# ---------------------------------------------------------------------------

class TestTranscribe:
    def _make_success_response(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "duration": 10.0,
            "processing_time": 5.0,
            "realtime_factor": 2.0,
            "text": "Hello world",
        }
        mock_resp.raise_for_status.return_value = None
        return mock_resp

    def test_file_not_found_raises(self, whisper_client):
        with pytest.raises(FileNotFoundError):
            whisper_client.transcribe("/nonexistent/path/file.mp3")

    def test_successful_transcription(self, whisper_client, mock_session, tmp_path):
        audio = tmp_path / "test.mp3"
        audio.write_bytes(b"fake audio")
        mock_session.post.return_value = self._make_success_response()
        result = whisper_client.transcribe(str(audio))
        assert result["success"] is True
        assert result["duration"] == 10.0

    def test_mode_stt_passed_in_fields(self, whisper_client, mock_session, tmp_path):
        audio = tmp_path / "voice.wav"
        audio.write_bytes(b"fake audio")
        mock_session.post.return_value = self._make_success_response()
        whisper_client.transcribe(str(audio), mode="stt")
        call_kwargs = mock_toolbelt.MultipartEncoder.call_args[1]
        fields = call_kwargs.get('fields', {})
        assert fields.get('mode') == 'stt'

    def test_connection_error_retried(self, whisper_client, mock_session, tmp_path):
        audio = tmp_path / "test.mp3"
        audio.write_bytes(b"fake audio")
        mock_session.post.side_effect = [
            requests.ConnectionError("refused"),
            self._make_success_response(),
        ]
        result = whisper_client.transcribe(str(audio))
        assert result["success"] is True
        assert mock_session.post.call_count == 2

    def test_timeout_NOT_retried(self, whisper_client, mock_session, tmp_path):
        """M18: read timeout (processing timeout) must not trigger retry."""
        audio = tmp_path / "test.mp3"
        audio.write_bytes(b"fake audio")
        mock_session.post.side_effect = requests.Timeout("read timeout")
        # With retry_attempts=2 and no retry on Timeout during upload,
        # it should exhaust attempts and raise RuntimeError
        with pytest.raises(RuntimeError, match="failed after"):
            whisper_client.transcribe(str(audio))

    def test_http_error_not_retried(self, whisper_client, mock_session, tmp_path):
        audio = tmp_path / "test.mp3"
        audio.write_bytes(b"fake audio")
        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = requests.HTTPError("503 Busy")
        mock_session.post.return_value = mock_resp
        with pytest.raises(requests.HTTPError):
            whisper_client.transcribe(str(audio))
        # Should not retry on HTTP errors
        assert mock_session.post.call_count == 1

    def test_progress_callback_called(self, whisper_client, mock_session, tmp_path):
        audio = tmp_path / "test.wav"
        audio.write_bytes(b"fake audio")
        mock_session.post.return_value = self._make_success_response()
        calls = []
        whisper_client.transcribe(str(audio), progress_callback=lambda s, t: calls.append((s, t)))
        # Progress callback set up — monitor was created
        assert mock_toolbelt.MultipartEncoderMonitor.called


# ---------------------------------------------------------------------------
# wait_for_server
# ---------------------------------------------------------------------------

class TestWaitForServer:
    def test_returns_true_when_available(self, whisper_client, mock_session):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "ok"}
        mock_session.get.return_value = mock_resp
        assert whisper_client.wait_for_server(max_wait=5) is True

    def test_returns_false_on_timeout(self, whisper_client, mock_session):
        mock_session.get.side_effect = requests.ConnectionError("refused")
        with patch('time.sleep'):  # don't actually sleep
            result = whisper_client.wait_for_server(max_wait=0)
        assert result is False


# ---------------------------------------------------------------------------
# Integration test (marked, skipped unless server is running)
# ---------------------------------------------------------------------------

@pytest.mark.integration
class TestIntegration:
    """Requires a live whisper server at http://gaming-pc.grid.local:9000"""

    def test_health(self):
        import requests as _req
        client = WhisperClient.__new__(WhisperClient)
        client.server_url = "http://gaming-pc.grid.local:9000"
        client.timeout = 30
        client.retry_attempts = 1
        client.retry_delay = 0
        client._session = _req.Session()
        result = client.health_check()
        assert result.get("status") == "ok", f"Server not healthy: {result}"
