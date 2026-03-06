"""Upload endpoint for file submission."""

import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from broker.logging import get_logger
from broker.models import ErrorResponse, FileSource, UploadOptions, UploadResponse
from broker.services.file_processor import (
    ALLOWED_EXTENSIONS,
    FileProcessingError,
    FileProcessor,
    get_file_processor,
)
from broker.services.job_service import JobService, get_job_service
from broker.services.storage import StorageService, get_storage_service

logger = get_logger(__name__)

router = APIRouter(tags=["upload"])


@router.post(
    "/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {"model": ErrorResponse, "description": "Invalid file type"},
        507: {"model": ErrorResponse, "description": "Storage full"},
    },
)
async def upload_file(
    file: Annotated[UploadFile, File(description="Video or audio file to transcribe")],
    options: Annotated[
        str,
        Form(
            description="JSON string with options: language, diarize, output_formats, priority"
        ),
    ] = "{}",
    file_processor: Annotated[FileProcessor, Depends(get_file_processor)] = None,  # type: ignore[assignment]
    job_service: Annotated[JobService, Depends(get_job_service)] = None,  # type: ignore[assignment]
    storage_service: Annotated[StorageService, Depends(get_storage_service)] = None,  # type: ignore[assignment]
) -> UploadResponse:
    """Upload a file for transcription.

    Accepts video files (mp4, mkv, webm, mov, avi) or audio files
    (mp3, wav, flac, m4a, ogg, opus).

    For video files, audio is automatically extracted. The file is queued
    for transcription and the job ID is returned immediately.

    Use the job ID to:
    - Check status: GET /jobs/{job_id}
    - Stream progress: GET /jobs/{job_id}/progress/stream
    - Download result: GET /files/{job_id}/result
    """
    assert file_processor is not None
    assert job_service is not None
    assert storage_service is not None

    log = logger.bind(filename=file.filename)
    log.info("Upload request received")

    # Parse options
    try:
        opts_dict = json.loads(options) if options else {}
        upload_options = UploadOptions(**opts_dict)
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid options: {e}",
        ) from e

    # Check filename
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is required",
        )

    # Check file extension
    if not file_processor.is_allowed_extension(file.filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File type not supported. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # Read file content
    content = await file.read()
    file_size = len(content)

    # Check storage quota
    if not storage_service.check_quota(file_size):
        used, total = storage_service.get_storage_usage()
        used_gb = used / (1024**3)
        total_gb = total / (1024**3)
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail=f"Storage full. Used: {used_gb:.1f}/{total_gb:.1f} GB",
        )

    # Generate file ID (UUID for storage)
    file_id = uuid4()

    try:
        # Process file (extract audio, get metadata)
        processed = await file_processor.process(
            file_id=file_id,
            content=content,
            original_name=file.filename,
        )

        # Create job - returns the PGQueuer integer job ID
        job_id = await job_service.create_job(
            file_id=file_id,
            original_name=file.filename,
            duration_seconds=processed.audio_info.duration_seconds,
            source=FileSource.REST_API,
            options=upload_options,
        )

        log.info(
            "Upload successful",
            job_id=job_id,
            duration_seconds=processed.audio_info.duration_seconds,
        )

        return UploadResponse(
            job_id=job_id,
            file_id=file_id,
            original_name=file.filename,
            duration_seconds=processed.audio_info.duration_seconds,
            file_size_bytes=file_size,
        )

    except FileProcessingError as e:
        log.error("File processing failed", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e
