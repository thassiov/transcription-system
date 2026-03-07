"""HTTP client for the Echo broker API."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import structlog

from client.config import get_settings

logger = structlog.get_logger(__name__)


@dataclass
class UploadResponse:
    """Response from file upload."""

    job_id: int  # PGQueuer integer ID for job status
    file_id: str  # UUID string for file downloads
    status: str
    original_name: str
    duration_seconds: float | None
    file_size_bytes: int
    message: str


@dataclass
class JobStatus:
    """Job status information."""

    job_id: int  # PGQueuer integer ID
    file_id: str | None  # UUID string for file downloads (may be None in batch responses)
    status: str
    original_name: str
    duration_seconds: float | None
    created_at: str | None
    started_at: str | None
    completed_at: str | None
    processing_time_seconds: float | None
    options: dict | None
    result: dict | None
    outputs: dict | None
    stage: str | None
    percent: int | None
    error: str | None


@dataclass
class TranscriptionResult:
    """Transcription result with files."""

    job_id: int  # PGQueuer integer ID
    file_id: str  # UUID string for file downloads
    language: str | None
    speakers: list[str]
    word_count: int | None
    segment_count: int | None
    files: dict[str, str]  # format -> content
    metadata: dict


class BrokerError(Exception):
    """Raised when broker API call fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class BrokerClient:
    """HTTP client for Echo broker API.

    Handles upload, status checks, and result downloads with
    proper error handling and logging.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: int | None = None,
    ) -> None:
        """Initialize the broker client.

        Args:
            base_url: Broker API URL (uses settings if None)
            timeout: Request timeout in seconds (uses settings if None)
        """
        settings = get_settings()
        self.base_url = (base_url or settings.broker_url).rstrip("/")
        self.timeout = timeout or settings.broker_timeout

        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "BrokerClient":
        """Enter async context."""
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout),
        )
        return self

    async def __aexit__(self, *args: Any) -> None:
        """Exit async context."""
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        """Get the HTTP client, raising if not in context."""
        if self._client is None:
            raise RuntimeError("BrokerClient must be used as async context manager")
        return self._client

    async def health_check(self) -> bool:
        """Check if broker is healthy.

        Returns:
            True if broker is reachable and healthy
        """
        try:
            response = await self.client.get("/health")
            if response.status_code == 200:
                data = response.json()
                return data.get("status") == "healthy"
            return False
        except httpx.RequestError as e:
            logger.warning("health_check_failed", error=str(e))
            return False

    async def upload(
        self,
        audio_path: Path,
        original_name: str | None = None,
        options: dict | None = None,
    ) -> UploadResponse:
        """Upload audio file for transcription.

        Args:
            audio_path: Path to audio file
            original_name: Original filename (defaults to audio filename)
            options: Transcription options (language, diarize, etc.)

        Returns:
            UploadResponse with job_id

        Raises:
            BrokerError: If upload fails
        """
        if original_name is None:
            original_name = audio_path.name

        log = logger.bind(
            file=original_name,
            audio_path=str(audio_path),
            size=audio_path.stat().st_size,
        )
        log.info("uploading_file")

        # Prepare multipart form data
        files = {
            "file": (original_name, audio_path.open("rb"), "audio/wav"),
        }

        data = {}
        if options:
            data["options"] = json.dumps(options)

        try:
            response = await self.client.post("/upload", files=files, data=data)
        except httpx.RequestError as e:
            log.error("upload_request_failed", error=str(e))
            raise BrokerError(f"Upload request failed: {e}") from e

        if response.status_code not in (200, 202):
            error_data = response.json() if response.content else {}
            error_msg = error_data.get("error", f"HTTP {response.status_code}")
            log.error("upload_failed", status=response.status_code, error=error_msg)
            raise BrokerError(error_msg, response.status_code)

        data = response.json()
        result = UploadResponse(
            job_id=data["job_id"],
            file_id=data["file_id"],
            status=data["status"],
            original_name=data["original_name"],
            duration_seconds=data.get("duration_seconds"),
            file_size_bytes=data.get("file_size_bytes", 0),
            message=data.get("message", ""),
        )

        log.info("upload_successful", job_id=result.job_id, file_id=result.file_id)
        return result

    async def get_job(self, job_id: int) -> JobStatus:
        """Get job status and details.

        Args:
            job_id: PGQueuer integer job ID

        Returns:
            JobStatus with current state

        Raises:
            BrokerError: If request fails or job not found
        """
        log = logger.bind(job_id=job_id)

        try:
            response = await self.client.get(f"/jobs/{job_id}")
        except httpx.RequestError as e:
            log.error("get_job_failed", error=str(e))
            raise BrokerError(f"Request failed: {e}") from e

        if response.status_code == 404:
            raise BrokerError("Job not found", 404)

        if response.status_code != 200:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get("error", f"HTTP {response.status_code}")
            raise BrokerError(error_msg, response.status_code)

        data = response.json()
        return JobStatus(
            job_id=data["job_id"],
            file_id=data["file_id"],
            status=data["status"],
            original_name=data.get("original_name", ""),
            duration_seconds=data.get("duration_seconds"),
            created_at=data.get("created_at"),
            started_at=data.get("started_at"),
            completed_at=data.get("completed_at"),
            processing_time_seconds=data.get("processing_time_seconds"),
            options=data.get("options"),
            result=data.get("result"),
            outputs=data.get("outputs"),
            stage=data.get("stage"),
            percent=data.get("percent"),
            error=data.get("error"),
        )

    async def get_jobs_batch(self, job_ids: list[int]) -> dict[int, JobStatus]:
        """Get status of multiple jobs at once.

        Args:
            job_ids: List of PGQueuer integer job IDs

        Returns:
            Dict mapping job_id to JobStatus

        Raises:
            BrokerError: If request fails
        """
        if not job_ids:
            return {}

        log = logger.bind(job_count=len(job_ids))
        log.debug("batch_status_check")

        try:
            response = await self.client.post(
                "/jobs/batch",
                json={"job_ids": job_ids},
            )
        except httpx.RequestError as e:
            log.error("batch_request_failed", error=str(e))
            raise BrokerError(f"Batch request failed: {e}") from e

        if response.status_code != 200:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get("error", f"HTTP {response.status_code}")
            raise BrokerError(error_msg, response.status_code)

        data = response.json()
        results: dict[int, JobStatus] = {}

        for job_id_str, job_data in data.get("jobs", {}).items():
            job_id = int(job_id_str)  # JSON keys are strings
            results[job_id] = JobStatus(
                job_id=job_id,
                file_id=job_data.get("file_id"),  # May not be present in batch response
                status=job_data.get("status", "unknown"),
                original_name=job_data.get("original_name", ""),
                duration_seconds=job_data.get("duration_seconds"),
                created_at=job_data.get("created_at"),
                started_at=job_data.get("started_at"),
                completed_at=job_data.get("completed_at"),
                processing_time_seconds=job_data.get("processing_time_seconds"),
                options=job_data.get("options"),
                result=job_data.get("result"),
                outputs=job_data.get("outputs"),
                stage=job_data.get("stage"),
                percent=job_data.get("percent"),
                error=job_data.get("error"),
            )

        log.debug("batch_check_complete", results=len(results))
        return results

    async def download_result(
        self,
        job_id: int,
        output_formats: list[str] | None = None,
    ) -> TranscriptionResult:
        """Download transcription results.

        Args:
            job_id: PGQueuer integer job ID
            output_formats: Formats to download (defaults to settings)

        Returns:
            TranscriptionResult with files and metadata

        Raises:
            BrokerError: If download fails
        """
        formats_to_download = (
            output_formats if output_formats is not None else get_settings().output_formats
        )

        log = logger.bind(job_id=job_id, formats=formats_to_download)
        log.info("downloading_results")

        # First get job details for metadata and file_id
        job = await self.get_job(job_id)

        if job.status != "successful":
            raise BrokerError(f"Job not successful: {job.status}")

        files: dict[str, str] = {}

        # Download each requested format using file_id (not job_id)
        for fmt in formats_to_download:
            try:
                response = await self.client.get(
                    f"/files/{job.file_id}/result",
                    params={"format": fmt},
                )

                if response.status_code == 200:
                    files[fmt] = response.text
                    log.debug("downloaded_format", format=fmt, size=len(response.text))
                else:
                    log.warning(
                        "format_download_failed",
                        format=fmt,
                        status=response.status_code,
                    )
            except httpx.RequestError as e:
                log.warning("format_download_error", format=fmt, error=str(e))

        if not files:
            raise BrokerError("Failed to download any result files")

        # Build metadata
        metadata = {
            "job_id": job_id,
            "file_id": job.file_id,
            "original_name": job.original_name,
            "broker_url": self.base_url,
            "source": {
                "duration_seconds": job.duration_seconds,
            },
            "processing": {
                "created_at": job.created_at,
                "completed_at": job.completed_at,
                "processing_time_seconds": job.processing_time_seconds,
            },
            "result": job.result or {},
        }

        # file_id is always present in full job response (only batch may omit it)
        assert job.file_id is not None, "file_id required for download"

        result = TranscriptionResult(
            job_id=job_id,
            file_id=job.file_id,
            language=job.result.get("language_detected") if job.result else None,
            speakers=job.result.get("speakers", []) if job.result else [],
            word_count=job.result.get("word_count") if job.result else None,
            segment_count=job.result.get("segment_count") if job.result else None,
            files=files,
            metadata=metadata,
        )

        log.info("download_complete", formats=list(files.keys()))
        return result

    async def get_progress(self, job_id: int) -> dict:
        """Get current job progress.

        Args:
            job_id: PGQueuer integer job ID

        Returns:
            Progress dict with stage, percent, message

        Raises:
            BrokerError: If request fails
        """
        try:
            response = await self.client.get(f"/jobs/{job_id}/progress")
        except httpx.RequestError as e:
            raise BrokerError(f"Progress request failed: {e}") from e

        if response.status_code != 200:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get("error", f"HTTP {response.status_code}")
            raise BrokerError(error_msg, response.status_code)

        return response.json()
