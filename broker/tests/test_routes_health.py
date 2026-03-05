"""Tests for health endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from broker.models import QueueStats
from broker.services.job_service import get_job_service
from broker.services.storage import get_storage_service
from broker.tests.conftest import create_test_app


class TestHealthEndpoint:
    """Test /health endpoint."""

    @pytest.fixture
    def client_with_mocks(self, test_settings, mock_storage_service):
        """Create test client with mocked dependencies."""
        app = create_test_app()

        # Override storage service dependency
        app.dependency_overrides[get_storage_service] = lambda: mock_storage_service

        with patch("broker.routes.health.check_connection") as mock_db:
            mock_db.return_value = True
            with TestClient(app, raise_server_exceptions=False) as client:
                yield client, mock_db

        app.dependency_overrides.clear()

    def test_health_healthy(self, client_with_mocks):
        """Test health endpoint when all systems healthy."""
        client, mock_db = client_with_mocks
        mock_db.return_value = True

        response = client.get("/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["database"] == "connected"
        assert "storage" in data

    def test_health_database_disconnected(self, client_with_mocks):
        """Test health endpoint when database is disconnected."""
        client, mock_db = client_with_mocks
        mock_db.return_value = False

        response = client.get("/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "unhealthy"
        assert data["database"] == "disconnected"


class TestMetricsEndpoint:
    """Test /metrics endpoint."""

    @pytest.fixture
    def client_with_job_service(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        mock_job_service.get_queue_stats.return_value = QueueStats(
            pending=5,
            processing=1,
            completed_today=10,
            failed_today=1,
        )

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client

        app.dependency_overrides.clear()

    def test_metrics_format(self, client_with_job_service):
        """Test that metrics are in Prometheus format."""
        client = client_with_job_service

        response = client.get("/metrics")

        assert response.status_code == 200
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
        # Should contain our custom metrics
        assert "echo_" in response.text or "HELP" in response.text


class TestDashboardStatusEndpoint:
    """Test /api/status endpoint."""

    @pytest.fixture
    def client_with_job_service(self, test_settings, mock_job_service):
        """Create test client with mocked job service."""
        app = create_test_app()

        mock_job_service.get_queue_stats.return_value = QueueStats(
            pending=5,
            processing=1,
            completed_today=10,
            failed_today=1,
        )
        mock_job_service.list_jobs.return_value = ([], 0)

        # Override dependency
        app.dependency_overrides[get_job_service] = lambda: mock_job_service

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client

        app.dependency_overrides.clear()

    def test_dashboard_status(self, client_with_job_service):
        """Test dashboard status endpoint."""
        client = client_with_job_service

        response = client.get("/api/status")

        assert response.status_code == 200
        data = response.json()
        assert "queue" in data
        assert data["queue"]["pending"] == 5
        assert data["queue"]["processing"] == 1
        assert data["queue"]["completed_today"] == 10
        assert data["queue"]["failed_today"] == 1
