"""Pydantic models for API request/response schemas."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# =============================================================================
# Enums
# =============================================================================


class JobStatus(StrEnum):
    """Job status values (matches PGQueuer status)."""

    QUEUED = "queued"
    PICKED = "picked"
    SUCCESSFUL = "successful"
    EXCEPTION = "exception"
    CANCELED = "canceled"


class JobStage(StrEnum):
    """Processing stage for progress reporting."""

    QUEUED = "queued"
    DOWNLOADING = "downloading"
    TRANSCRIBING = "transcribing"
    DIARIZING = "diarizing"
    UPLOADING = "uploading"
    COMPLETE = "complete"
    FAILED = "failed"


class FileSource(StrEnum):
    """How the file was submitted."""

    REST_API = "rest_api"
    WEB_UI = "web_ui"
    DIRECTORY_WATCH = "directory_watch"
    REMOTE_CLIENT = "remote_client"


class OutputFormat(StrEnum):
    """Available output formats."""

    JSON = "json"
    SRT = "srt"
    VTT = "vtt"
    TXT = "txt"


# =============================================================================
# Upload
# =============================================================================


class UploadOptions(BaseModel):
    """Options for file upload."""

    model_config = ConfigDict(use_enum_values=True)

    language: str = Field(default="auto", description="Language code or 'auto' for detection")
    diarize: bool = Field(default=True, description="Enable speaker diarization")
    output_formats: list[OutputFormat] = Field(
        default=[OutputFormat.JSON, OutputFormat.SRT, OutputFormat.TXT],
        description="Output formats to generate",
    )
    priority: int = Field(default=0, ge=-100, le=100, description="Job priority (higher = urgent)")


class UploadResponse(BaseModel):
    """Response from file upload."""

    job_id: int
    file_id: UUID  # For file downloads/uploads
    status: JobStatus = JobStatus.QUEUED
    original_name: str
    duration_seconds: float | None = None
    file_size_bytes: int
    message: str = "File queued for transcription"


# =============================================================================
# Jobs
# =============================================================================


class JobSummary(BaseModel):
    """Brief job information for list views."""

    job_id: int
    status: JobStatus
    original_name: str
    duration_seconds: float | None = None
    created_at: datetime
    completed_at: datetime | None = None
    processing_time_seconds: float | None = None


class JobDetail(BaseModel):
    """Full job information."""

    job_id: int
    file_id: UUID  # Needed for file downloads
    status: JobStatus
    original_name: str
    duration_seconds: float | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    processing_time_seconds: float | None = None
    options: UploadOptions
    result: dict[str, Any] | None = None
    outputs: dict[str, str] | None = None
    error_message: str | None = None


class JobListResponse(BaseModel):
    """Response for job list endpoint."""

    jobs: list[JobSummary]
    total: int
    limit: int
    offset: int


class JobBatchRequest(BaseModel):
    """Request for batch job status check."""

    job_ids: list[int] = Field(..., min_length=1, max_length=100)


class JobBatchStatus(BaseModel):
    """Status of a single job in batch response."""

    status: JobStatus
    stage: JobStage | None = None
    percent: int | None = None
    completed_at: datetime | None = None


class JobBatchResponse(BaseModel):
    """Response for batch job status check."""

    jobs: dict[str, JobBatchStatus]


class JobCancelResponse(BaseModel):
    """Response for job cancellation."""

    job_id: int
    status: JobStatus
    message: str


# =============================================================================
# Progress
# =============================================================================


class JobProgress(BaseModel):
    """Current job progress."""

    job_id: int
    stage: JobStage
    percent: int = Field(ge=0, le=100)
    message: str | None = None
    updated_at: datetime


# =============================================================================
# Files
# =============================================================================


class ResultUpload(BaseModel):
    """Result metadata from worker."""

    success: bool
    language: str | None = None
    speakers: list[str] = Field(default_factory=list)
    segments: list[dict[str, Any]] = Field(default_factory=list)
    word_count: int = 0
    processing_time_seconds: float = 0


class ResultUploadResponse(BaseModel):
    """Response for result upload."""

    job_id: int
    status: str = "result_received"
    files_saved: list[str]


# =============================================================================
# Health & Status
# =============================================================================


class StorageStatus(BaseModel):
    """Storage usage information."""

    used_gb: float
    total_gb: float
    percent: float


class WorkerStatus(BaseModel):
    """Worker health information."""

    reachable: bool
    last_heartbeat: datetime | None = None


class HealthResponse(BaseModel):
    """Health check response."""

    status: str  # "healthy", "degraded", "unhealthy"
    database: str  # "connected", "disconnected"
    storage: StorageStatus
    worker: WorkerStatus | None = None


class QueueStats(BaseModel):
    """Queue statistics."""

    pending: int
    processing: int
    completed_today: int
    failed_today: int


class DashboardStatus(BaseModel):
    """Dashboard status response."""

    current_job: JobSummary | None = None
    queue: QueueStats
    worker: WorkerStatus | None = None


# =============================================================================
# Errors
# =============================================================================


class ErrorResponse(BaseModel):
    """Standard error response."""

    error: str
    detail: str | None = None
    job_id: int | None = None
