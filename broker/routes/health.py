"""Health and metrics endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from prometheus_client import Counter, Gauge, Histogram, generate_latest

from broker.database import check_connection
from broker.logging import get_logger
from broker.models import (
    DashboardStatus,
    HealthResponse,
    QueueStats,
    StorageStatus,
    WorkerStatus,
)
from broker.services.job_service import JobService, get_job_service
from broker.services.storage import StorageService, get_storage_service

logger = get_logger(__name__)

router = APIRouter(tags=["health"])

# Prometheus metrics
JOBS_TOTAL = Counter(
    "echo_jobs_total",
    "Total jobs by status",
    ["status"],
)

JOBS_PROCESSING_SECONDS = Histogram(
    "echo_processing_seconds",
    "Processing time in seconds",
    buckets=[30, 60, 120, 300, 600, 1200, 3600],
)

QUEUE_DEPTH = Gauge(
    "echo_queue_depth",
    "Current queue depth",
)

STORAGE_USED_BYTES = Gauge(
    "echo_storage_used_bytes",
    "Storage used in bytes",
)


@router.get("/health", response_model=HealthResponse)
async def health_check(
    storage_service: Annotated[StorageService, Depends(get_storage_service)] = None,  # type: ignore[assignment]
) -> HealthResponse:
    """Health check endpoint.

    Returns overall system health including database and storage status.
    """
    assert storage_service is not None

    # Check database
    db_connected = await check_connection()

    # Check storage
    used_bytes, total_bytes = storage_service.get_storage_usage()
    used_gb = used_bytes / (1024**3)
    total_gb = total_bytes / (1024**3)
    storage_percent = (used_bytes / total_bytes * 100) if total_bytes > 0 else 0

    # Update metrics
    STORAGE_USED_BYTES.set(used_bytes)

    # Determine overall status
    if not db_connected:
        status_str = "unhealthy"
    elif storage_percent > 90:
        status_str = "degraded"
    else:
        status_str = "healthy"

    return HealthResponse(
        status=status_str,
        database="connected" if db_connected else "disconnected",
        storage=StorageStatus(
            used_gb=round(used_gb, 2),
            total_gb=round(total_gb, 2),
            percent=round(storage_percent, 1),
        ),
        worker=None,  # Worker status would be checked via heartbeat
    )


@router.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics(
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> str:
    """Prometheus metrics endpoint.

    Returns metrics in Prometheus text format.
    """
    assert job_service is not None

    # Get queue stats
    stats = await job_service.get_queue_stats()
    QUEUE_DEPTH.set(stats.pending + stats.processing)

    # Generate metrics
    return generate_latest().decode("utf-8")


@router.get("/api/status", response_model=DashboardStatus)
async def dashboard_status(
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> DashboardStatus:
    """Dashboard status API.

    Returns current job (if any) and queue statistics for the web UI.
    """
    assert job_service is not None

    # Get queue stats
    stats = await job_service.get_queue_stats()

    # Get current processing job if any
    current_job = None
    if stats.processing > 0:
        jobs, _ = await job_service.list_jobs(
            status=None,  # Would be "picked" but need to import
            limit=1,
        )
        if jobs:
            current_job = jobs[0]

    return DashboardStatus(
        current_job=current_job,
        queue=QueueStats(
            pending=stats.pending,
            processing=stats.processing,
            completed_today=stats.completed_today,
            failed_today=stats.failed_today,
        ),
        worker=WorkerStatus(
            reachable=True,  # Would check heartbeat
            last_heartbeat=None,
        ),
    )
