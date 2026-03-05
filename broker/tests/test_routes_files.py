"""Tests for file serving endpoints."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from broker.services.job_service import get_job_service
from broker.services.storage import get_storage_service
from broker.tests.conftest import create_test_app


class TestGetSource:
    """Test GET /files/{id}/source endpoint."""

    @pytest.fixture
    def client_with_source(self, test_settings, temp_storage_dir):
        """Create test client with mocked storage."""
        app = create_test_app()

        file_id = uuid4()
        source_path = temp_storage_dir / str(file_id) / "source.wav"
        source_path.parent.mkdir(parents=True)

        # Create minimal WAV file
        wav_content = b"RIFF" + b"\x00" * 40
        source_path.write_bytes(wav_content)

        # Create mock storage service
        mock_storage = MagicMock()
        mock_storage.get_source_path.return_value = source_path
        mock_storage.file_exists.return_value = True

        # Override dependency
        app.dependency_overrides[get_storage_service] = lambda: mock_storage

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, file_id, source_path

        # Clean up override
        app.dependency_overrides.clear()

    def test_get_source_success(self, client_with_source):
        """Test downloading source audio."""
        client, file_id, source_path = client_with_source

        response = client.get(f"/files/{file_id}/source")

        assert response.status_code == 200
        assert response.headers["content-type"] == "audio/wav"

    def test_get_source_not_found(self, client_with_source):
        """Test downloading non-existent source."""
        client, _, source_path = client_with_source
        # Remove the file
        source_path.unlink()

        response = client.get(f"/files/{uuid4()}/source")

        assert response.status_code == 404


class TestUploadResult:
    """Test POST /files/{id}/result endpoint."""

    @pytest.fixture
    def client_for_upload(self, test_settings, mock_storage_service, mock_job_service):
        """Create test client with mocked services."""
        app = create_test_app()

        # Override dependencies
        app.dependency_overrides[get_storage_service] = lambda: mock_storage_service
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_storage_service, mock_job_service

        # Clean up
        app.dependency_overrides.clear()

    def test_upload_result_success(self, client_for_upload):
        """Test uploading transcription result."""
        client, mock_storage, mock_job = client_for_upload
        file_id = uuid4()

        result_json = '{"text": "Hello world", "segments": [], "speakers": []}'

        response = client.post(
            f"/files/{file_id}/result",
            data={"result": result_json},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "result_received"
        assert "transcript.json" in data["files_saved"]

    def test_upload_result_with_srt(self, client_for_upload):
        """Test uploading result with SRT file."""
        client, mock_storage, mock_job = client_for_upload
        file_id = uuid4()

        result_json = '{"text": "Hello world", "segments": []}'
        srt_content = "1\n00:00:00,000 --> 00:00:05,000\nHello world\n"

        response = client.post(
            f"/files/{file_id}/result",
            data={"result": result_json},
            files={"srt": ("transcript.srt", srt_content.encode(), "text/plain")},
        )

        assert response.status_code == 200
        data = response.json()
        assert "transcript.srt" in data["files_saved"]

    def test_upload_result_invalid_json(self, client_for_upload):
        """Test uploading invalid JSON result."""
        client, _, _ = client_for_upload
        file_id = uuid4()

        response = client.post(
            f"/files/{file_id}/result",
            data={"result": "not valid json"},
        )

        assert response.status_code == 400

    def test_upload_result_file_not_found(self, client_for_upload):
        """Test uploading result for non-existent file."""
        client, mock_storage, _ = client_for_upload
        mock_storage.file_exists.return_value = False
        file_id = uuid4()

        response = client.post(
            f"/files/{file_id}/result",
            data={"result": '{"text": "test"}'},
        )

        assert response.status_code == 404


class TestGetResult:
    """Test GET /files/{id}/result endpoint."""

    @pytest.fixture
    def client_with_result(self, test_settings, mock_storage_service):
        """Create test client with mocked storage."""
        app = create_test_app()

        mock_storage_service.output_exists.return_value = True
        mock_storage_service.read_output.return_value = '{"text": "Hello world"}'

        # Override dependency
        app.dependency_overrides[get_storage_service] = lambda: mock_storage_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, mock_storage_service

        # Clean up
        app.dependency_overrides.clear()

    def test_get_result_json(self, client_with_result):
        """Test downloading JSON result."""
        client, _ = client_with_result
        file_id = uuid4()

        response = client.get(f"/files/{file_id}/result?format=json")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"

    def test_get_result_srt(self, client_with_result):
        """Test downloading SRT result."""
        client, mock_storage = client_with_result
        mock_storage.read_output.return_value = "1\n00:00:00,000 --> 00:00:05,000\nHello\n"
        file_id = uuid4()

        response = client.get(f"/files/{file_id}/result?format=srt")

        assert response.status_code == 200
        assert response.headers["content-type"] == "text/plain; charset=utf-8"

    def test_get_result_not_found(self, client_with_result):
        """Test downloading non-existent result."""
        client, mock_storage = client_with_result
        mock_storage.output_exists.return_value = False
        file_id = uuid4()

        response = client.get(f"/files/{file_id}/result?format=json")

        assert response.status_code == 404
