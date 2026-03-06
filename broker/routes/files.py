"""File serving endpoints."""

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, Response

from broker.logging import get_logger
from broker.models import ErrorResponse, OutputFormat, ResultUploadResponse
from broker.services.job_service import JobService, get_job_service
from broker.services.storage import StorageService, get_storage_service

logger = get_logger(__name__)

router = APIRouter(prefix="/files", tags=["files"])


@router.get(
    "/{file_id}/source",
    responses={
        200: {"content": {"audio/wav": {}}},
        404: {"model": ErrorResponse},
    },
)
async def get_source(
    file_id: UUID,
    storage_service: Annotated[StorageService, Depends(get_storage_service)] = None,  # type: ignore[assignment]
) -> FileResponse:
    """Download the source audio file.

    Used by the worker to fetch audio for processing.
    Returns the extracted WAV audio, not the original video.
    """
    assert storage_service is not None

    source_path = storage_service.get_source_path(file_id)

    if not source_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source audio not found: {file_id}",
        )

    return FileResponse(
        path=source_path,
        media_type="audio/wav",
        filename="source.wav",
    )


@router.post(
    "/{file_id}/result",
    response_model=ResultUploadResponse,
    responses={404: {"model": ErrorResponse}},
)
async def upload_result(
    file_id: UUID,
    result: Annotated[str, Form(description="JSON result from transcription")],
    srt: Annotated[UploadFile | None, File(description="SRT subtitle file")] = None,
    txt: Annotated[UploadFile | None, File(description="Plain text transcript")] = None,
    vtt: Annotated[UploadFile | None, File(description="VTT subtitle file")] = None,
    storage_service: Annotated[StorageService, Depends(get_storage_service)] = None,  # type: ignore[assignment]
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
) -> ResultUploadResponse:
    """Upload transcription results.

    Called by the worker when processing completes. Saves all result files
    and updates job status. The worker then returns normally from the job
    function and PGQueuer marks the job as successful.
    """
    assert storage_service is not None
    assert job_service is not None

    log = logger.bind(file_id=str(file_id))

    if not storage_service.file_exists(file_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File not found: {file_id}",
        )

    # Parse result JSON
    try:
        result_data: dict[str, Any] = json.loads(result)
    except json.JSONDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid result JSON: {e}",
        ) from e

    files_saved: list[str] = []

    # Save JSON result
    await storage_service.save_output(file_id, "json", json.dumps(result_data, indent=2))
    files_saved.append("transcript.json")

    # Save optional files
    if srt:
        content = await srt.read()
        await storage_service.save_output(file_id, "srt", content.decode("utf-8"))
        files_saved.append("transcript.srt")

    if txt:
        content = await txt.read()
        await storage_service.save_output(file_id, "txt", content.decode("utf-8"))
        files_saved.append("transcript.txt")

    if vtt:
        content = await vtt.read()
        await storage_service.save_output(file_id, "vtt", content.decode("utf-8"))
        files_saved.append("transcript.vtt")

    # Look up job ID from file ID
    job_id = await job_service.get_job_id_by_file_id(file_id)
    if job_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job not found for file: {file_id}",
        )

    # Update job with result
    await job_service.mark_completed(
        job_id=job_id,
        result=result_data,
        processing_time=result_data.get("processing_time", 0),
    )

    log.info("Result uploaded", files_saved=files_saved, job_id=job_id)

    return ResultUploadResponse(
        job_id=job_id,
        files_saved=files_saved,
    )


@router.get(
    "/{file_id}/result",
    responses={
        200: {
            "content": {
                "application/json": {},
                "text/plain": {},
            }
        },
        404: {"model": ErrorResponse},
    },
)
async def get_result(
    file_id: UUID,
    format_type: Annotated[
        OutputFormat,
        Query(alias="format", description="Output format"),
    ] = OutputFormat.JSON,
    storage_service: Annotated[StorageService, Depends(get_storage_service)] = None,  # type: ignore[assignment]
) -> Response:
    """Download transcription output.

    Available formats: json, srt, vtt, txt
    """
    assert storage_service is not None

    # Map format to extension and media type
    format_map = {
        OutputFormat.JSON: ("json", "application/json"),
        OutputFormat.SRT: ("srt", "text/plain"),
        OutputFormat.VTT: ("vtt", "text/plain"),
        OutputFormat.TXT: ("txt", "text/plain"),
    }

    ext, media_type = format_map[format_type]

    if not storage_service.output_exists(file_id, ext):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Output not found: {file_id}/{ext}",
        )

    content = await storage_service.read_output(file_id, ext)

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="transcript.{ext}"',
        },
    )
