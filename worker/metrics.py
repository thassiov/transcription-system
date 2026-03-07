"""Prometheus metrics for the worker."""

from prometheus_client import Counter, Gauge, Histogram, Info

# Worker info
WORKER_INFO = Info(
    "echo_worker",
    "Worker information",
)

# Job counters
JOBS_PROCESSED_TOTAL = Counter(
    "echo_worker_jobs_processed_total",
    "Total number of jobs processed",
    ["status"],  # successful, failed
)

JOBS_IN_PROGRESS = Gauge(
    "echo_worker_jobs_in_progress",
    "Number of jobs currently being processed",
)

# Processing time histogram
JOB_DURATION_SECONDS = Histogram(
    "echo_worker_job_duration_seconds",
    "Job processing duration in seconds",
    buckets=[30, 60, 120, 300, 600, 1200, 1800, 3600],
)

# Audio processing
AUDIO_DURATION_SECONDS_TOTAL = Counter(
    "echo_worker_audio_duration_seconds_total",
    "Total audio duration processed in seconds",
)

AUDIO_FILE_SIZE_BYTES_TOTAL = Counter(
    "echo_worker_audio_file_size_bytes_total",
    "Total audio file size processed in bytes",
)

# Stage timing
STAGE_DURATION_SECONDS = Histogram(
    "echo_worker_stage_duration_seconds",
    "Duration of each processing stage",
    ["stage"],  # downloading, transcribing, diarizing, uploading
    buckets=[5, 10, 30, 60, 120, 300, 600],
)

# Errors
ERRORS_TOTAL = Counter(
    "echo_worker_errors_total",
    "Total number of errors by type",
    ["error_type"],  # download, transcription, diarization, upload, unknown
)

# Connection health
BROKER_REQUESTS_TOTAL = Counter(
    "echo_worker_broker_requests_total",
    "Total requests to broker",
    ["method", "endpoint", "status"],
)

SPEACHES_REQUESTS_TOTAL = Counter(
    "echo_worker_speaches_requests_total",
    "Total requests to Speaches",
    ["operation", "status"],  # transcribe, diarize; success, error
)


def init_worker_info(version: str, worker_id: str) -> None:
    """Initialize worker info metric.

    Args:
        version: Worker version
        worker_id: Unique worker identifier
    """
    WORKER_INFO.info(
        {
            "version": version,
            "worker_id": worker_id,
        }
    )
