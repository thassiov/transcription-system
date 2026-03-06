"""HTTP client for broker API."""

import json
from pathlib import Path
from typing import Any

import httpx

from worker.logging import get_logger

logger = get_logger(__name__)


class BrokerClientError(Exception):
    """Error communicating with broker."""


class BrokerClient:
    """Client for broker file operations.

    Handles downloading source audio and uploading transcription results.
    """

    def __init__(self, base_url: str, timeout: float = 300) -> None:
        """Initialize the broker client.

        Args:
            base_url: Broker API base URL
            timeout: Request timeout in seconds (default 5 minutes for large files)
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
            )
        return self._client

    async def download_source(self, file_id: str, dest_path: Path) -> None:
        """Download source audio file from broker.

        This downloads the extracted WAV audio, not the original video.

        Args:
            file_id: File/job ID
            dest_path: Local path to save the audio file

        Raises:
            BrokerClientError: If download fails
        """
        url = f"{self.base_url}/files/{file_id}/source"
        log = logger.bind(file_id=file_id, url=url)

        log.info("Downloading source audio")

        try:
            client = await self._get_client()

            async with client.stream("GET", url) as response:
                response.raise_for_status()

                # Ensure parent directory exists
                dest_path.parent.mkdir(parents=True, exist_ok=True)

                total_size = 0
                with open(dest_path, "wb") as f:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
                        total_size += len(chunk)

            log.info("Download complete", size_bytes=total_size)

        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise BrokerClientError(f"Source file not found: {file_id}") from e
            raise BrokerClientError(f"Download failed: {e.response.status_code}") from e
        except httpx.RequestError as e:
            raise BrokerClientError(f"Connection error: {e}") from e

    async def upload_result(
        self,
        file_id: str,
        result: dict[str, Any],
        srt: str | None = None,
        txt: str | None = None,
        vtt: str | None = None,
    ) -> None:
        """Upload transcription results to broker.

        Args:
            file_id: File/job ID
            result: Transcription result dict (required)
            srt: SRT subtitle content (optional)
            txt: Plain text content (optional)
            vtt: VTT subtitle content (optional)

        Raises:
            BrokerClientError: If upload fails
        """
        url = f"{self.base_url}/files/{file_id}/result"
        log = logger.bind(file_id=file_id)

        log.info("Uploading results")

        try:
            client = await self._get_client()

            # result is a form field, not a file
            data = {"result": json.dumps(result)}

            # Additional outputs are files
            files: dict[str, tuple[str, str | bytes, str]] = {}
            if srt:
                files["srt"] = ("transcript.srt", srt, "text/plain")
            if txt:
                files["txt"] = ("transcript.txt", txt, "text/plain")
            if vtt:
                files["vtt"] = ("transcript.vtt", vtt, "text/plain")

            response = await client.post(url, data=data, files=files if files else None)
            response.raise_for_status()

            log.info("Upload complete", files=list(files.keys()))

        except httpx.HTTPStatusError as e:
            raise BrokerClientError(f"Upload failed: {e.response.status_code}") from e
        except httpx.RequestError as e:
            raise BrokerClientError(f"Connection error: {e}") from e

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
