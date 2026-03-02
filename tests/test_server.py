"""
Unit tests for whisper-server/server.py

We mock out transcribe_audio and get_system_info so tests run without
torch/whisperx/CUDA installed.
"""

import sys
import os
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# Add whisper-server to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'whisper-server'))

# Mock heavy imports before importing server
sys.modules['transcribe'] = MagicMock()

_FAKE_SYSTEM_INFO = {
    "status": "ok",
    "state": "idle",
    "model": "small",
    "device": "cuda",
    "gpu": "NVIDIA GeForce GTX 1650",
    "vram_total": "4.0GB",
    "vram_free": "2.1GB",
    "compute_type": "float16",
    "diarization_available": True,
    "vram_total_bytes": 4_294_967_296,
    "vram_used_bytes": 2_147_483_648,
}

_FAKE_RESULT = {
    "success": True,
    "duration": 10.0,
    "language": "en",
    "processing_time": 5.0,
    "realtime_factor": 2.0,
    "speakers": ["SPEAKER_00"],
    "segments": [{"start": 0.0, "end": 2.0, "text": "Hello", "speaker": "SPEAKER_00"}],
    "text": "[SPEAKER_00] Hello",
    "model": "small",
    "device": "cuda",
}

import server  # noqa: E402 — must come after sys.modules mock


@pytest.fixture(autouse=True)
def patch_transcribe_module():
    """Patch get_system_info and transcribe_audio for every test."""
    with patch('server.get_system_info', return_value=_FAKE_SYSTEM_INFO), \
         patch('server.transcribe_audio', return_value=_FAKE_RESULT):
        yield


@pytest.fixture
def client(tmp_path):
    """Flask test client with isolated metrics files."""
    server.app.config['TESTING'] = True
    server._METRICS_FILE = tmp_path / "metrics.json"
    server._ERRORS_FILE = tmp_path / "errors.json"
    # Reset semaphore — may have been acquired by a previous test
    server._transcribe_semaphore = threading.Semaphore(1)
    # Reset status
    with server._status_lock:
        server._status.update({
            "state": "idle", "stage": None, "file": None,
            "file_size_bytes": None, "bytes_received": 0,
            "bytes_total": 0, "started_at": None,
            "error": None, "last_completed": None,
        })
    with server._metrics_lock:
        server._metrics.update({
            "transcriptions_total": 0, "transcriptions_failed": 0,
            "audio_seconds_total": 0.0, "processing_seconds_total": 0.0,
            "last_realtime_factor": 0.0, "last_duration_seconds": 0.0,
            "last_processing_seconds": 0.0, "currently_processing": 0,
        })
    with server.app.test_client() as c:
        yield c


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------

class TestHealth:
    def test_returns_ok(self, client):
        resp = client.get('/health')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'ok'

    def test_includes_system_info(self, client):
        resp = client.get('/health')
        data = resp.get_json()
        assert data['gpu'] == 'NVIDIA GeForce GTX 1650'
        assert data['model'] == 'small'


# ---------------------------------------------------------------------------
# /status
# ---------------------------------------------------------------------------

class TestStatus:
    def test_idle_state(self, client):
        resp = client.get('/status')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['state'] == 'idle'


# ---------------------------------------------------------------------------
# /transcribe
# ---------------------------------------------------------------------------

class TestTranscribe:
    def _upload(self, client, filename='test.mp3', content=b'fake audio bytes'):
        data = {'file': (MagicMock(read=lambda: content, filename=filename),)}
        return client.post(
            '/transcribe',
            data={'file': (content, filename)},
            content_type='multipart/form-data',
        )

    def test_missing_file_returns_400(self, client):
        resp = client.post('/transcribe', data={}, content_type='multipart/form-data')
        assert resp.status_code == 400

    def test_unsupported_extension_returns_400(self, client):
        resp = client.post(
            '/transcribe',
            data={'file': (b'data', 'audio.avi123')},
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400

    def test_successful_transcription(self, client, tmp_path):
        # Create a real temp file so file.save() works
        audio = tmp_path / "test.mp3"
        audio.write_bytes(b"fake audio")
        with open(audio, 'rb') as fh:
            resp = client.post(
                '/transcribe',
                data={'file': (fh, 'test.mp3')},
                content_type='multipart/form-data',
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['success'] is True
        assert data['duration'] == 10.0

    def test_concurrent_request_returns_503(self, client, tmp_path):
        # Acquire semaphore to simulate in-progress transcription
        server._transcribe_semaphore.acquire()
        with server._status_lock:
            server._status['state'] = 'processing'
            server._status['file'] = 'other.mp3'
        try:
            audio = tmp_path / "test.mp3"
            audio.write_bytes(b"fake audio")
            with open(audio, 'rb') as fh:
                resp = client.post(
                    '/transcribe',
                    data={'file': (fh, 'test.mp3')},
                    content_type='multipart/form-data',
                )
            assert resp.status_code == 503
            data = resp.get_json()
            assert 'busy' in data['error'].lower()
        finally:
            server._transcribe_semaphore.release()

    def test_stt_mode_passes_align_false(self, client, tmp_path):
        """stt mode should not call align or diarize."""
        audio = tmp_path / "voice.wav"
        audio.write_bytes(b"fake audio")
        with patch('server.transcribe_audio', return_value=_FAKE_RESULT) as mock_ta:
            with open(audio, 'rb') as fh:
                client.post(
                    '/transcribe',
                    data={'file': (fh, 'voice.wav'), 'mode': 'stt'},
                    content_type='multipart/form-data',
                )
            call_kwargs = mock_ta.call_args[1] if mock_ta.call_args else {}
            assert call_kwargs.get('align') is False
            assert call_kwargs.get('diarize') is False


# ---------------------------------------------------------------------------
# /errors
# ---------------------------------------------------------------------------

class TestErrors:
    def test_empty_errors(self, client):
        resp = client.get('/errors')
        assert resp.status_code == 200
        assert resp.get_json() == []

    def test_logged_error_returned(self, client):
        server._log_error('broken.mp3', 'CUDA out of memory')
        resp = client.get('/errors')
        data = resp.get_json()
        assert len(data) == 1
        assert data[0]['file'] == 'broken.mp3'
        assert 'CUDA out of memory' in data[0]['error']


# ---------------------------------------------------------------------------
# /metrics
# ---------------------------------------------------------------------------

class TestMetrics:
    def test_prometheus_format(self, client):
        resp = client.get('/metrics')
        assert resp.status_code == 200
        assert resp.content_type == 'text/plain; charset=utf-8'
        text = resp.get_data(as_text=True)
        assert 'whisper_transcriptions_total' in text
        assert 'whisper_currently_processing' in text
