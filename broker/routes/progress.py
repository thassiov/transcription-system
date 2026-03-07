"""Progress streaming endpoints using Server-Sent Events."""

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sse_starlette.sse import EventSourceResponse

from broker.logging import get_logger
from broker.models import ErrorResponse, JobStage
from broker.services.job_service import JobNotFoundError, JobService, get_job_service

logger = get_logger(__name__)

router = APIRouter(prefix="/jobs", tags=["progress"])

# Keep-alive interval in seconds
KEEPALIVE_INTERVAL = 30

# Poll interval for progress updates in seconds
POLL_INTERVAL = 0.5


async def progress_event_generator(
    job_id: int,
    job_service: JobService,
) -> AsyncGenerator[dict[str, str], None]:
    """Generate SSE events for job progress.

    Yields progress updates until job completes or fails.
    Sends keepalive pings every 30 seconds.
    """
    log = logger.bind(job_id=str(job_id))
    log.info("SSE stream started")

    last_percent = -1
    last_stage = ""
    keepalive_counter = 0

    try:
        while True:
            # Get current progress
            try:
                progress = await job_service.get_progress(job_id)
            except JobNotFoundError:
                yield {
                    "event": "error",
                    "data": json.dumps({"error": "Job not found"}),
                }
                break

            # Send update if progress changed
            if progress.percent != last_percent or progress.stage.value != last_stage:
                yield {
                    "event": "progress",
                    "data": json.dumps(
                        {
                            "job_id": str(job_id),
                            "stage": progress.stage.value,
                            "percent": progress.percent,
                            "message": progress.message,
                        }
                    ),
                }
                last_percent = progress.percent
                last_stage = progress.stage.value

            # Check for terminal states
            if progress.stage in (JobStage.COMPLETE, JobStage.FAILED):
                log.info("SSE stream ended", stage=progress.stage.value)
                break

            # Keepalive ping
            keepalive_counter += 1
            if keepalive_counter >= KEEPALIVE_INTERVAL / POLL_INTERVAL:
                yield {"event": "ping", "data": ""}
                keepalive_counter = 0

            await asyncio.sleep(POLL_INTERVAL)

    except asyncio.CancelledError:
        log.info("SSE stream cancelled")
        raise


@router.get(
    "/{job_id}/progress/stream",
    responses={
        200: {"content": {"text/event-stream": {}}},
        404: {"model": ErrorResponse},
    },
)
async def stream_progress(
    job_id: int,
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> EventSourceResponse:
    """Stream job progress using Server-Sent Events.

    Provides real-time progress updates without polling.
    The stream closes automatically when the job completes or fails.

    Events:
    - progress: Progress update with stage, percent, and message
    - ping: Keepalive ping (every 30 seconds)
    - error: Error notification

    Example client (JavaScript):
    ```javascript
    const eventSource = new EventSource(`/jobs/${jobId}/progress/stream`);
    eventSource.addEventListener('progress', (event) => {
        const data = JSON.parse(event.data);
        console.log(`${data.stage}: ${data.percent}%`);
        if (data.stage === 'complete' || data.stage === 'failed') {
            eventSource.close();
        }
    });
    ```
    """
    assert job_service is not None

    # Verify job exists
    try:
        await job_service.get_progress(job_id)
    except JobNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        ) from e

    return EventSourceResponse(
        progress_event_generator(job_id, job_service),
        media_type="text/event-stream",
    )
