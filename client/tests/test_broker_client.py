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
    async def test_client_property_raises_outside_context(self, mock_settings: None) -> None:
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

        respx.get("http://test-broker:8080/health").mock(return_value=httpx.Response(500))

        async with BrokerClient() as client:
            result = await client.health_check()
            assert result is False


class TestUploadResponse:
    """Test UploadResponse dataclass."""

    def test_creation(self) -> None:
        """Test creating upload response."""
        response = UploadResponse(
            job_id=123,
            file_id="file-uuid-123",
            status="queued",
            original_name="video.mp4",
            duration_seconds=120.5,
            file_size_bytes=1024,
            message="File queued",
        )

        assert response.job_id == 123
        assert response.file_id == "file-uuid-123"
        assert response.status == "queued"
        assert response.duration_seconds == 120.5


class TestJobStatus:
    """Test JobStatus dataclass."""

    def test_creation(self) -> None:
        """Test creating job status."""
        status = JobStatus(
            job_id=123,
            file_id="file-uuid-123",
            status="successful",
            original_name="video.mp4",
            duration_seconds=120.5,
            created_at="2026-03-05T10:00:00Z",
            started_at="2026-03-05T10:00:05Z",
            completed_at="2026-03-05T10:02:00Z",
            processing_time_seconds=115,
            options={"language": "auto"},
            result={"language_detected": "en"},
            outputs={"json": "/files/file-uuid-123/result.json"},
            stage="complete",
            percent=100,
            error=None,
        )

        assert status.job_id == 123
        assert status.file_id == "file-uuid-123"
        assert status.status == "successful"
        assert status.processing_time_seconds == 115


class TestTranscriptionResult:
    """Test TranscriptionResult dataclass."""

    def test_creation(self) -> None:
        """Test creating transcription result."""
        result = TranscriptionResult(
            job_id=123,
            file_id="file-uuid-123",
            language="en",
            speakers=["SPEAKER_00", "SPEAKER_01"],
            word_count=500,
            segment_count=25,
            files={"json": "{}", "srt": "1\n..."},
            metadata={"broker_url": "http://broker"},
        )

        assert result.job_id == 123
        assert result.file_id == "file-uuid-123"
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


class TestBrokerClientUpload:
    """Test BrokerClient upload method."""

    @pytest.mark.asyncio
    async def test_upload_success(
        self, mock_settings: None, respx_mock: pytest.fixture, tmp_path: Path
    ) -> None:
        """Test successful file upload."""
        import respx

        respx.post("http://test-broker:8080/upload").mock(
            return_value=httpx.Response(
                202,
                json={
                    "job_id": 123,
                    "file_id": "file-uuid-123",
                    "status": "queued",
                    "original_name": "test.wav",
                    "duration_seconds": 60.0,
                    "file_size_bytes": 44,
                    "message": "Queued",
                },
            )
        )

        # Create test file
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"RIFF" + b"\x00" * 40)

        async with BrokerClient() as client:
            result = await client.upload(audio_file)

        assert result.job_id == 123
        assert result.file_id == "file-uuid-123"
        assert result.status == "queued"

    @pytest.mark.asyncio
    async def test_upload_with_options(
        self, mock_settings: None, respx_mock: pytest.fixture, tmp_path: Path
    ) -> None:
        """Test upload with custom options."""
        import respx

        respx.post("http://test-broker:8080/upload").mock(
            return_value=httpx.Response(
                202,
                json={
                    "job_id": 123,
                    "file_id": "file-uuid-123",
                    "status": "queued",
                    "original_name": "custom.wav",
                    "duration_seconds": None,
                    "file_size_bytes": 44,
                    "message": "",
                },
            )
        )

        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"RIFF" + b"\x00" * 40)

        async with BrokerClient() as client:
            result = await client.upload(
                audio_file,
                original_name="custom.wav",
                options={"language": "en"},
            )

        assert result.original_name == "custom.wav"

    @pytest.mark.asyncio
    async def test_upload_error_response(
        self, mock_settings: None, respx_mock: pytest.fixture, tmp_path: Path
    ) -> None:
        """Test upload when broker returns error."""
        import respx

        respx.post("http://test-broker:8080/upload").mock(
            return_value=httpx.Response(400, json={"error": "Invalid file"})
        )

        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"RIFF" + b"\x00" * 40)

        async with BrokerClient() as client:
            with pytest.raises(BrokerError) as exc_info:
                await client.upload(audio_file)

        assert exc_info.value.status_code == 400


class TestBrokerClientGetJob:
    """Test BrokerClient get_job method."""

    @pytest.mark.asyncio
    async def test_get_job_success(self, mock_settings: None, respx_mock: pytest.fixture) -> None:
        """Test getting job status."""
        import respx

        respx.get("http://test-broker:8080/jobs/123").mock(
            return_value=httpx.Response(
                200,
                json={
                    "job_id": 123,
                    "file_id": "file-uuid-123",
                    "status": "successful",
                    "original_name": "test.wav",
                    "duration_seconds": 60.0,
                    "created_at": "2026-03-05T10:00:00Z",
                    "completed_at": "2026-03-05T10:01:00Z",
                    "processing_time_seconds": 60.0,
                    "result": {"word_count": 100},
                },
            )
        )

        async with BrokerClient() as client:
            result = await client.get_job(123)

        assert result.job_id == 123
        assert result.file_id == "file-uuid-123"
        assert result.status == "successful"

    @pytest.mark.asyncio
    async def test_get_job_not_found(self, mock_settings: None, respx_mock: pytest.fixture) -> None:
        """Test getting non-existent job."""
        import respx

        respx.get("http://test-broker:8080/jobs/999").mock(return_value=httpx.Response(404))

        async with BrokerClient() as client:
            with pytest.raises(BrokerError) as exc_info:
                await client.get_job(999)

        assert exc_info.value.status_code == 404


class TestBrokerClientBatchStatus:
    """Test BrokerClient get_jobs_batch method."""

    @pytest.mark.asyncio
    async def test_batch_empty_list(self, mock_settings: None) -> None:
        """Test batch with empty list."""
        async with BrokerClient() as client:
            result = await client.get_jobs_batch([])

        assert result == {}

    @pytest.mark.asyncio
    async def test_batch_success(self, mock_settings: None, respx_mock: pytest.fixture) -> None:
        """Test batch status check."""
        import respx

        respx.post("http://test-broker:8080/jobs/batch").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": {
                        "1": {"status": "successful", "file_id": "file-uuid-1"},
                        "2": {"status": "queued", "file_id": "file-uuid-2"},
                    }
                },
            )
        )

        async with BrokerClient() as client:
            result = await client.get_jobs_batch([1, 2])

        assert len(result) == 2
        assert result[1].status == "successful"
        assert result[2].status == "queued"


class TestBrokerClientDownloadResult:
    """Test BrokerClient download_result method."""

    @pytest.mark.asyncio
    async def test_download_success(self, mock_settings: None, respx_mock: pytest.fixture) -> None:
        """Test downloading transcription results."""
        import respx

        # Mock job status
        respx.get("http://test-broker:8080/jobs/123").mock(
            return_value=httpx.Response(
                200,
                json={
                    "job_id": 123,
                    "file_id": "file-uuid-123",
                    "status": "successful",
                    "original_name": "test.wav",
                    "duration_seconds": 60.0,
                    "created_at": "2026-03-05T10:00:00Z",
                    "completed_at": "2026-03-05T10:01:00Z",
                    "processing_time_seconds": 60.0,
                    "result": {"language_detected": "en", "word_count": 100},
                },
            )
        )

        # Mock result download (uses file_id)
        respx.get(
            "http://test-broker:8080/files/file-uuid-123/result",
            params={"format": "json"},
        ).mock(return_value=httpx.Response(200, text='{"text": "Hello"}'))

        respx.get(
            "http://test-broker:8080/files/file-uuid-123/result",
            params={"format": "txt"},
        ).mock(return_value=httpx.Response(200, text="Hello"))

        async with BrokerClient() as client:
            result = await client.download_result(123, output_formats=["json", "txt"])

        assert result.job_id == 123
        assert result.file_id == "file-uuid-123"
        assert result.language == "en"
        assert "json" in result.files
        assert "txt" in result.files

    @pytest.mark.asyncio
    async def test_download_job_not_successful(
        self, mock_settings: None, respx_mock: pytest.fixture
    ) -> None:
        """Test download when job not successful."""
        import respx

        respx.get("http://test-broker:8080/jobs/123").mock(
            return_value=httpx.Response(
                200,
                json={
                    "job_id": 123,
                    "file_id": "file-uuid-123",
                    "status": "failed",
                    "original_name": "test.wav",
                },
            )
        )

        async with BrokerClient() as client:
            with pytest.raises(BrokerError, match="Job not successful"):
                await client.download_result(123)


class TestBrokerClientProgress:
    """Test BrokerClient get_progress method."""

    @pytest.mark.asyncio
    async def test_get_progress_success(
        self, mock_settings: None, respx_mock: pytest.fixture
    ) -> None:
        """Test getting job progress."""
        import respx

        respx.get("http://test-broker:8080/jobs/123/progress").mock(
            return_value=httpx.Response(
                200,
                json={
                    "stage": "transcribing",
                    "percent": 45,
                    "message": "Processing...",
                },
            )
        )

        async with BrokerClient() as client:
            result = await client.get_progress(123)

        assert result["stage"] == "transcribing"
        assert result["percent"] == 45

    @pytest.mark.asyncio
    async def test_get_progress_error(
        self, mock_settings: None, respx_mock: pytest.fixture
    ) -> None:
        """Test progress when broker returns error."""
        import respx

        respx.get("http://test-broker:8080/jobs/123/progress").mock(
            return_value=httpx.Response(500, json={"error": "Internal error"})
        )

        async with BrokerClient() as client:
            with pytest.raises(BrokerError):
                await client.get_progress(123)
