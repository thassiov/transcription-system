"""Tests for upload endpoint."""

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from broker.main import create_app
from broker.services.file_processor import FileProcessingError


@dataclass
class MockAudioInfo:
    """Mock AudioInfo for testing."""

    duration_seconds: float = 120.5
    sample_rate: int = 16000
    channels: int = 1
    format: str = "wav"
    path: Path = Path("/tmp/source.wav")


@dataclass
class MockProcessedFile:
    """Mock ProcessedFile for testing."""

    file_id: uuid4 = None
    original_name: str = "test.wav"
    original_size: int = 1024
    checksum: str = "abc123"
    audio_info: MockAudioInfo = None
    storage_dir: Path = Path("/tmp/storage")

    def __post_init__(self):
        if self.file_id is None:
            self.file_id = uuid4()
        if self.audio_info is None:
            self.audio_info = MockAudioInfo()


class TestUploadEndpoint:
    """Test POST /upload endpoint."""

    @pytest.fixture
    def client_for_upload(
        self, test_settings, mock_file_processor, mock_job_service, mock_storage_service
    ):
        """Create test client with mocked services."""
        app = create_app()

        mock_file_processor.process.return_value = MockProcessedFile()

        with patch("broker.routes.upload.get_file_processor") as mock_fp:
            with patch("broker.routes.upload.get_job_service") as mock_js:
                with patch("broker.routes.upload.get_storage_service") as mock_ss:
                    mock_fp.return_value = mock_file_processor
                    mock_js.return_value = mock_job_service
                    mock_ss.return_value = mock_storage_service

                    with TestClient(app, raise_server_exceptions=False) as client:
                        yield client, mock_file_processor, mock_job_service, mock_storage_service

    def test_upload_audio_file(self, client_for_upload, sample_audio_content):
        """Test uploading an audio file."""
        client, mock_fp, mock_js, _ = client_for_upload

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
        )

        assert response.status_code == 202
        data = response.json()
        assert "job_id" in data
        assert data["status"] == "queued"
        assert data["original_name"] == "test.wav"
        assert data["message"] == "File queued for transcription"

    def test_upload_video_file(self, client_for_upload):
        """Test uploading a video file."""
        client, mock_fp, mock_js, _ = client_for_upload

        # Minimal video-like content
        video_content = b"\x00" * 1024

        response = client.post(
            "/upload",
            files={"file": ("test.mp4", video_content, "video/mp4")},
        )

        assert response.status_code == 202

    def test_upload_with_options(self, client_for_upload, sample_audio_content):
        """Test uploading with custom options."""
        client, mock_fp, mock_js, _ = client_for_upload

        options = '{"language": "en", "diarize": false, "priority": 10}'

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
            data={"options": options},
        )

        assert response.status_code == 202

    def test_upload_invalid_extension(self, client_for_upload):
        """Test uploading file with invalid extension."""
        client, _, _, _ = client_for_upload

        response = client.post(
            "/upload",
            files={"file": ("test.txt", b"hello world", "text/plain")},
        )

        assert response.status_code == 400
        assert "not supported" in response.json()["detail"]

    def test_upload_invalid_options_json(self, client_for_upload, sample_audio_content):
        """Test uploading with invalid options JSON."""
        client, _, _, _ = client_for_upload

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
            data={"options": "not json"},
        )

        assert response.status_code == 400
        assert "Invalid options" in response.json()["detail"]

    def test_upload_no_filename(self, client_for_upload, sample_audio_content):
        """Test uploading without filename."""
        client, _, _, _ = client_for_upload

        response = client.post(
            "/upload",
            files={"file": ("", sample_audio_content, "audio/wav")},
        )

        assert response.status_code == 400

    def test_upload_storage_full(self, client_for_upload, sample_audio_content):
        """Test uploading when storage is full."""
        client, _, _, mock_storage = client_for_upload
        mock_storage.check_quota.return_value = False
        mock_storage.get_storage_usage.return_value = (99 * 1024**3, 100 * 1024**3)

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
        )

        assert response.status_code == 507
        assert "Storage full" in response.json()["detail"]

    def test_upload_processing_error(self, client_for_upload, sample_audio_content):
        """Test upload when file processing fails."""
        client, mock_fp, _, _ = client_for_upload
        mock_fp.process.side_effect = FileProcessingError("ffmpeg failed")

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
        )

        assert response.status_code == 400
        assert "ffmpeg failed" in response.json()["detail"]

    def test_upload_returns_duration(self, client_for_upload, sample_audio_content):
        """Test that upload response includes audio duration."""
        client, mock_fp, _, _ = client_for_upload

        processed = MockProcessedFile()
        processed.audio_info.duration_seconds = 3600.5
        mock_fp.process.return_value = processed

        response = client.post(
            "/upload",
            files={"file": ("test.wav", sample_audio_content, "audio/wav")},
        )

        assert response.status_code == 202
        data = response.json()
        assert data["duration_seconds"] == 3600.5


class TestUploadValidation:
    """Test upload input validation."""

    def test_allowed_video_extensions(self):
        """Test that all video extensions are allowed."""
        from broker.services.file_processor import VIDEO_EXTENSIONS, FileProcessor

        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}")
            assert FileProcessor.is_video(f"test{ext}")

    def test_allowed_audio_extensions(self):
        """Test that all audio extensions are allowed."""
        from broker.services.file_processor import AUDIO_EXTENSIONS, FileProcessor

        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}")
            assert FileProcessor.is_audio(f"test{ext}")
