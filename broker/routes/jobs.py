"""Job management endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from broker.logging import get_logger
from broker.models import (
    ErrorResponse,
    JobBatchRequest,
    JobBatchResponse,
    JobCancelResponse,
    JobDetail,
    JobListResponse,
    JobProgress,
    JobStatus,
)
from broker.services.job_service import JobNotFoundError, JobService, get_job_service

logger = get_logger(__name__)

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get(
    "",
    response_model=JobListResponse,
)
async def list_jobs(
    status_filter: Annotated[
        JobStatus | None,
        Query(alias="status", description="Filter by job status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100, description="Max results")] = 50,
    offset: Annotated[int, Query(ge=0, description="Pagination offset")] = 0,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> JobListResponse:
    """List jobs with optional filtering.

    Returns jobs sorted by creation time (newest first).
    """
    assert job_service is not None

    jobs, total = await job_service.list_jobs(
        status=status_filter,
        limit=limit,
        offset=offset,
    )

    return JobListResponse(
        jobs=jobs,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{job_id}",
    response_model=JobDetail,
    responses={404: {"model": ErrorResponse}},
)
async def get_job(
    job_id: UUID,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> JobDetail:
    """Get detailed job information.

    Returns full job details including options, result summary, and output URLs.
    """
    assert job_service is not None

    try:
        return await job_service.get_job(job_id)
    except JobNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        ) from e


@router.post(
    "/batch",
    response_model=JobBatchResponse,
)
async def get_batch_status(
    request: JobBatchRequest,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> JobBatchResponse:
    """Get status of multiple jobs at once.

    Useful for remote clients to efficiently check status of many jobs.
    Maximum 100 job IDs per request.
    """
    assert job_service is not None

    jobs = await job_service.get_batch_status(request.job_ids)
    return JobBatchResponse(jobs=jobs)


@router.delete(
    "/{job_id}",
    response_model=JobCancelResponse,
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse, "description": "Job cannot be cancelled"},
    },
)
async def cancel_job(
    job_id: UUID,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> JobCancelResponse:
    """Cancel a queued or running job.

    Only jobs with status 'queued' or 'picked' can be cancelled.
    Completed, failed, or already cancelled jobs cannot be cancelled.
    """
    assert job_service is not None

    log = logger.bind(job_id=str(job_id))

    try:
        new_status = await job_service.cancel_job(job_id)
        log.info("Job cancelled")
        return JobCancelResponse(
            job_id=job_id,
            status=new_status,
            message="Job cancelled",
        )
    except JobNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        ) from e
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        ) from e


@router.get(
    "/{job_id}/progress",
    response_model=JobProgress,
    responses={404: {"model": ErrorResponse}},
)
async def get_progress(
    job_id: UUID,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> JobProgress:
    """Get current job progress.

    For real-time updates, use the SSE stream endpoint instead.
    This endpoint is for polling fallback when SSE is not available.
    """
    assert job_service is not None

    try:
        return await job_service.get_progress(job_id)
    except JobNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        ) from e
