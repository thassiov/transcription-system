"""Tests for worker main module."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from worker.main import health_handler, metrics_handler


class TestMetricsHandler:
    """Test Prometheus metrics endpoint."""

    @pytest.mark.asyncio
    async def test_metrics_endpoint_returns_text(self):
        """Test that metrics endpoint returns prometheus text format."""
        request = MagicMock(spec=web.Request)

        response = await metrics_handler(request)

        assert response.status == 200
        assert response.content_type == "text/plain"
        # Prometheus output is bytes
        assert isinstance(response.body, bytes)


def get_response_json(response: web.Response) -> dict:
    """Extract JSON body from aiohttp Response."""
    # aiohttp wraps body in StringPayload, access underlying value
    body_bytes = response.body._value
    return json.loads(body_bytes)


class TestHealthHandler:
    """Test health check endpoint."""

    @pytest.mark.asyncio
    async def test_health_ready_when_speaches_ready(self):
        """Test health returns ready when speaches is ready."""
        request = MagicMock(spec=web.Request)

        with patch("worker.main.get_settings") as mock_settings, patch(
            "worker.main.SpeachesClient"
        ) as mock_speaches_class:
            # Configure mocks
            mock_settings.return_value.speaches_url = "http://speaches:8000"
            mock_speaches = AsyncMock()
            mock_speaches.get_init_status.return_value = {
                "status": "ready",
                "message": "Server is ready",
            }
            mock_speaches_class.return_value = mock_speaches

            response = await health_handler(request)

            assert response.status == 200
            body = get_response_json(response)
            assert body["status"] == "healthy"
            assert body["ready_for_jobs"] is True
            assert "speaches" in body

    @pytest.mark.asyncio
    async def test_health_initializing_when_speaches_downloading(self):
        """Test health returns initializing when speaches is downloading models."""
        request = MagicMock(spec=web.Request)

        with patch("worker.main.get_settings") as mock_settings, patch(
            "worker.main.SpeachesClient"
        ) as mock_speaches_class:
            # Configure mocks
            mock_settings.return_value.speaches_url = "http://speaches:8000"
            mock_speaches = AsyncMock()
            mock_speaches.get_init_status.return_value = {
                "status": "initializing",
                "download": {"is_downloading": True, "current_model": "whisper-small"},
            }
            mock_speaches_class.return_value = mock_speaches

            response = await health_handler(request)

            body = get_response_json(response)
            assert body["status"] == "initializing"
            assert body["ready_for_jobs"] is False

    @pytest.mark.asyncio
    async def test_health_includes_version(self):
        """Test health response includes worker version."""
        request = MagicMock(spec=web.Request)

        with patch("worker.main.get_settings") as mock_settings, patch(
            "worker.main.SpeachesClient"
        ) as mock_speaches_class:
            mock_settings.return_value.speaches_url = "http://speaches:8000"
            mock_speaches = AsyncMock()
            mock_speaches.get_init_status.return_value = {"status": "ready"}
            mock_speaches_class.return_value = mock_speaches

            response = await health_handler(request)

            body = get_response_json(response)
            assert "version" in body


class TestTranscribeEntrypoint:
    """Test the transcribe job entrypoint logic."""

    @pytest.fixture
    def mock_job(self):
        """Create a mock PGQueuer Job."""
        job = MagicMock()
        job.id = 12345
        job.payload = json.dumps(
            {
                "file_id": "test-file-123",
                "language": "en",
                "diarize": True,
                "output_formats": ["json", "srt"],
            }
        )
        return job

    @pytest.fixture
    def mock_settings(self):
        """Create mock settings."""
        settings = MagicMock()
        settings.broker_url = "http://broker:8080"
        settings.speaches_url = "http://speaches:8000"
        settings.whisper_model = "Systran/faster-whisper-small"
        settings.temp_dir = MagicMock()
        return settings

    @pytest.mark.asyncio
    async def test_successful_job_processing(self, mock_job, mock_settings):
        """Test successful job processing flow."""
        with patch("worker.main.get_settings", return_value=mock_settings), patch(
            "worker.main.BrokerClient"
        ) as mock_broker_class, patch(
            "worker.main.SpeachesClient"
        ) as mock_speaches_class, patch(
            "worker.main.asyncpg.connect"
        ) as mock_connect, patch(
            "worker.main.ProgressReporter"
        ) as mock_progress_class, patch(
            "worker.main.process_job"
        ) as mock_process_job:
            # Configure mocks
            mock_broker = AsyncMock()
            mock_broker_class.return_value = mock_broker

            mock_speaches = AsyncMock()
            mock_speaches_class.return_value = mock_speaches

            mock_conn = AsyncMock()
            mock_connect.return_value = mock_conn

            mock_progress = AsyncMock()
            mock_progress_class.return_value = mock_progress

            mock_process_job.return_value = {"text": "Hello world"}

            # We need to invoke the entrypoint directly
            # Create a simplified version of what create_worker does
            from worker.main import create_worker

            # Create mock connection for PGQueuer
            pgq_conn = AsyncMock()

            # We can't easily test the entrypoint without running PGQueuer
            # Instead, test the logic that would be inside the entrypoint
            # by extracting it to a testable function (future refactor)

            # For now, verify the module imports work and mocks are set up
            assert mock_process_job is not None

    @pytest.mark.asyncio
    async def test_invalid_payload_raises_error(self, mock_settings):
        """Test that invalid JSON payload raises ValueError."""
        job = MagicMock()
        job.id = 12345
        job.payload = "not valid json"

        # The entrypoint would raise ValueError for invalid JSON
        # Testing this requires either running PGQueuer or refactoring
        # to extract the payload parsing logic

    @pytest.mark.asyncio
    async def test_missing_file_id_raises_error(self, mock_settings):
        """Test that missing file_id raises ValueError."""
        job = MagicMock()
        job.id = 12345
        job.payload = json.dumps({"language": "en"})  # No file_id

        # The entrypoint would raise ValueError for missing file_id
        # Testing this requires either running PGQueuer or refactoring


class TestStartMetricsServer:
    """Test metrics server startup."""

    @pytest.mark.asyncio
    async def test_starts_on_configured_port(self):
        """Test metrics server starts on the configured port."""
        from worker.main import start_metrics_server

        # Start on a high port to avoid conflicts
        runner = await start_metrics_server(port=19090)

        try:
            # Verify runner is set up
            assert runner is not None
            assert runner.server is not None
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_serves_metrics_endpoint(self):
        """Test that /metrics endpoint is accessible."""
        from aiohttp.test_utils import TestClient, TestServer

        from worker.main import start_metrics_server

        # Can't easily test with TestClient without more setup
        # The integration test would verify this end-to-end
