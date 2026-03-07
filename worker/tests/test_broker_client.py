"""Tests for broker client."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from worker.broker_client import BrokerClient, BrokerClientError


class TestBrokerClient:
    """Test BrokerClient class."""

    def test_init(self) -> None:
        """Test client initialization."""
        client = BrokerClient("http://broker:8080", timeout=60)
        assert client.base_url == "http://broker:8080"
        assert client.timeout == 60

    def test_init_strips_trailing_slash(self) -> None:
        """Test that trailing slash is stripped from base URL."""
        client = BrokerClient("http://broker:8080/")
        assert client.base_url == "http://broker:8080"


class TestDownloadSource:
    """Test download_source method."""

    @pytest.mark.asyncio
    async def test_download_success(self, tmp_path: Path) -> None:
        """Test successful download."""
        dest_path = tmp_path / "audio.wav"
        audio_content = b"fake audio content"

        # Create async generator for aiter_bytes
        async def aiter_bytes(chunk_size: int = 65536):
            yield audio_content

        # Create mock response
        mock_response = AsyncMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.aiter_bytes = aiter_bytes

        # Mock the context manager
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.stream = MagicMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")
            await client.download_source("test-file-id", dest_path)

            # Check that stream was called with correct URL
            mock_client.stream.assert_called_once_with(
                "GET",
                "http://broker:8080/files/test-file-id/source",
            )

            # Check file was written
            assert dest_path.exists()
            assert dest_path.read_bytes() == audio_content

    @pytest.mark.asyncio
    async def test_download_404_raises_error(self, tmp_path: Path) -> None:
        """Test that 404 raises BrokerClientError."""
        dest_path = tmp_path / "audio.wav"

        # Create mock 404 response
        mock_response = MagicMock()
        mock_response.status_code = 404

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.stream = MagicMock()
            mock_client.stream.return_value.__aenter__ = AsyncMock(
                side_effect=httpx.HTTPStatusError(
                    "Not found",
                    request=MagicMock(),
                    response=mock_response,
                )
            )
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")

            with pytest.raises(BrokerClientError, match="Source file not found"):
                await client.download_source("missing-id", dest_path)

    @pytest.mark.asyncio
    async def test_download_connection_error(self, tmp_path: Path) -> None:
        """Test that connection error raises BrokerClientError."""
        dest_path = tmp_path / "audio.wav"

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.stream = MagicMock()
            mock_client.stream.return_value.__aenter__ = AsyncMock(
                side_effect=httpx.RequestError("Connection refused")
            )
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")

            with pytest.raises(BrokerClientError, match="Connection error"):
                await client.download_source("test-id", dest_path)


class TestUploadResult:
    """Test upload_result method."""

    @pytest.mark.asyncio
    async def test_upload_success(self) -> None:
        """Test successful upload."""
        result = {"segments": [], "language": "en"}

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_response = MagicMock()
            mock_response.raise_for_status = MagicMock()
            mock_client.post = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")
            await client.upload_result(
                "test-file-id",
                result=result,
                srt="1\n00:00:00,000 --> 00:00:05,000\nHello\n",
                txt="Hello",
            )

            # Check that post was called
            mock_client.post.assert_called_once()
            call_args = mock_client.post.call_args
            assert call_args[0][0] == "http://broker:8080/files/test-file-id/result"
            assert "files" in call_args[1]

    @pytest.mark.asyncio
    async def test_upload_with_all_formats(self) -> None:
        """Test upload with all output formats."""
        result = {"segments": []}

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_response = MagicMock()
            mock_response.raise_for_status = MagicMock()
            mock_client.post = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")
            await client.upload_result(
                "test-id",
                result=result,
                srt="srt content",
                txt="txt content",
                vtt="vtt content",
            )

            # Check all files were included
            call_args = mock_client.post.call_args
            data = call_args[1]["data"]
            files = call_args[1]["files"]
            # result is sent as form data, not a file
            assert "result" in data
            assert "srt" in files
            assert "txt" in files
            assert "vtt" in files

    @pytest.mark.asyncio
    async def test_upload_error_raises(self) -> None:
        """Test that upload error raises BrokerClientError."""
        result = {"segments": []}

        mock_response = MagicMock()
        mock_response.status_code = 500

        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(
                side_effect=httpx.HTTPStatusError(
                    "Server error",
                    request=MagicMock(),
                    response=mock_response,
                )
            )
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")

            with pytest.raises(BrokerClientError, match="Upload failed"):
                await client.upload_result("test-id", result=result)


class TestClose:
    """Test close method."""

    @pytest.mark.asyncio
    async def test_close_client(self) -> None:
        """Test closing the client."""
        with patch("worker.broker_client.httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client_class.return_value = mock_client

            client = BrokerClient("http://broker:8080")

            # Initialize client
            await client._get_client()
            assert client._client is not None

            # Close client
            await client.close()
            mock_client.aclose.assert_called_once()
            assert client._client is None

    @pytest.mark.asyncio
    async def test_close_without_init(self) -> None:
        """Test closing without initialization is safe."""
        client = BrokerClient("http://broker:8080")
        await client.close()  # Should not raise


class TestBrokerClientError:
    """Test BrokerClientError exception."""

    def test_error_message(self) -> None:
        """Test error message."""
        error = BrokerClientError("Test error message")
        assert str(error) == "Test error message"
