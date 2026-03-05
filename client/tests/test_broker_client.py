"""Tests for broker client."""

from pathlib import Path

import httpx
import pytest

from client.broker_client import (
    BrokerClient,
    BrokerError,
    JobStatus,
    TranscriptionResult,
    UploadResponse,
)
from client.config import Settings, configure


@pytest.fixture
def mock_settings(tmp_path: Path) -> None:
    """Configure settings for tests."""
    configure(
        Settings(
            broker_url="http://test-broker:8080",
            broker_timeout=30,
            registry_dir=tmp_path,
        )
    )


class TestBrokerClient:
    """Test BrokerClient class."""

    @pytest.mark.asyncio
    async def test_context_manager(self, mock_settings: None) -> None:
        """Test client as async context manager."""
        async with BrokerClient() as client:
            assert client._client is not None

        # Client should be closed after exit
        assert client._client is None

    @pytest.mark.asyncio
    async def test_client_property_raises_outside_context(
        self, mock_settings: None
    ) -> None:
        """Test that client property raises outside context."""
        client = BrokerClient()
        with pytest.raises(RuntimeError, match="must be used as async context manager"):
            _ = client.client

    @pytest.mark.asyncio
    async def test_health_check_success(
        self, mock_settings: None, respx_mock: pytest.fixture
    ) -> None:
        """Test successful health check."""
        import respx

        respx.get("http://test-broker:8080/health").mock(
            return_value=httpx.Response(200, json={"status": "healthy"})
        )

        async with BrokerClient() as client:
            result = await client.health_check()
            assert result is True

    @pytest.mark.asyncio
    async def test_health_check_failure(
        self, mock_settings: None, respx_mock: pytest.fixture
    ) -> None:
        """Test failed health check."""
        import respx

        respx.get("http://test-broker:8080/health").mock(
            return_value=httpx.Response(500)
        )

        async with BrokerClient() as client:
            result = await client.health_check()
            assert result is False


class TestUploadResponse:
    """Test UploadResponse dataclass."""

    def test_creation(self) -> None:
        """Test creating upload response."""
        response = UploadResponse(
            job_id="test-123",
            status="queued",
            original_name="video.mp4",
            duration_seconds=120.5,
            file_size_bytes=1024,
            message="File queued",
        )

        assert response.job_id == "test-123"
        assert response.status == "queued"
        assert response.duration_seconds == 120.5


class TestJobStatus:
    """Test JobStatus dataclass."""

    def test_creation(self) -> None:
        """Test creating job status."""
        status = JobStatus(
            job_id="test-123",
            status="successful",
            original_name="video.mp4",
            duration_seconds=120.5,
            created_at="2026-03-05T10:00:00Z",
            started_at="2026-03-05T10:00:05Z",
            completed_at="2026-03-05T10:02:00Z",
            processing_time_seconds=115,
            options={"language": "auto"},
            result={"language_detected": "en"},
            outputs={"json": "/files/test/result.json"},
            stage="complete",
            percent=100,
            error=None,
        )

        assert status.job_id == "test-123"
        assert status.status == "successful"
        assert status.processing_time_seconds == 115


class TestTranscriptionResult:
    """Test TranscriptionResult dataclass."""

    def test_creation(self) -> None:
        """Test creating transcription result."""
        result = TranscriptionResult(
            job_id="test-123",
            language="en",
            speakers=["SPEAKER_00", "SPEAKER_01"],
            word_count=500,
            segment_count=25,
            files={"json": "{}", "srt": "1\n..."},
            metadata={"broker_url": "http://broker"},
        )

        assert result.job_id == "test-123"
        assert result.language == "en"
        assert len(result.speakers) == 2
        assert "json" in result.files


class TestBrokerError:
    """Test BrokerError exception."""

    def test_with_status_code(self) -> None:
        """Test error with status code."""
        error = BrokerError("Not found", 404)
        assert str(error) == "Not found"
        assert error.status_code == 404

    def test_without_status_code(self) -> None:
        """Test error without status code."""
        error = BrokerError("Connection failed")
        assert str(error) == "Connection failed"
        assert error.status_code is None


# Fixture for respx mocking
@pytest.fixture
def respx_mock():
    """Enable respx mocking."""
    import respx

    with respx.mock:
        yield
