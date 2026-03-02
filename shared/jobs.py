"""
Job queue operations using PostgreSQL.

This module provides functions for creating, claiming, and managing jobs
in the transcription queue. The queue uses FOR UPDATE SKIP LOCKED for
safe concurrent job claiming.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from uuid import uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from shared.db import session_scope
from shared.models import Job, JobStatus, Worker, WorkerStatus

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Job Creation
# ---------------------------------------------------------------------------


def create_job(
    source_path: str,
    *,
    priority: int = 0,
    options: Optional[dict] = None,
    calculate_checksum: bool = True,
    session: Optional[Session] = None,
) -> Job:
    """
    Create a new transcription job.
    
    Args:
        source_path: Path to the source audio/video file
        priority: Job priority (-100 to 100, higher = more urgent)
        options: Transcription options (diarize, language, mode, etc.)
        calculate_checksum: Whether to calculate SHA256 checksum
        session: Optional existing session (creates new if not provided)
    
    Returns:
        The created Job object
    """
    path = Path(source_path)
    
    if not path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")
    
    # Calculate file info
    file_size = path.stat().st_size
    checksum = None
    if calculate_checksum:
        checksum = _calculate_checksum(path)
    
    # Create job
    job = Job(
        id=str(uuid4()),
        source_path=str(path.resolve()),
        source_filename=path.name,
        source_size_bytes=file_size,
        source_checksum=checksum,
        priority=priority,
        status=JobStatus.PENDING.value,
        options=options or {},
    )
    
    def _create(sess: Session) -> Job:
        sess.add(job)
        sess.flush()
        logger.info(
            "Created job %s for %s (size=%d, priority=%d)",
            job.id[:8], job.source_filename, file_size, priority
        )
        return job
    
    if session is not None:
        return _create(session)
    else:
        with session_scope() as sess:
            return _create(sess)


def find_duplicate_job(checksum: str, session: Optional[Session] = None) -> Optional[Job]:
    """
    Find an existing job with the same checksum.
    
    Returns the job if found (completed, processing, or pending), None otherwise.
    """
    def _find(sess: Session) -> Optional[Job]:
        return sess.execute(
            select(Job)
            .where(Job.source_checksum == checksum)
            .where(Job.status.in_([
                JobStatus.PENDING.value,
                JobStatus.PROCESSING.value,
                JobStatus.COMPLETED.value,
            ]))
            .order_by(Job.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
    
    if session is not None:
        return _find(session)
    else:
        with session_scope() as sess:
            return _find(sess)


def _calculate_checksum(path: Path, block_size: int = 65536) -> str:
    """Calculate SHA256 checksum of a file."""
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(block_size), b""):
            sha256.update(block)
    return sha256.hexdigest()


# ---------------------------------------------------------------------------
# Job Claiming (Worker Operations)
# ---------------------------------------------------------------------------


def claim_next_job(worker_id: str, session: Optional[Session] = None) -> Optional[Job]:
    """
    Claim the next available job from the queue.
    
    Uses FOR UPDATE SKIP LOCKED to safely claim jobs without blocking
    other workers.
    
    Args:
        worker_id: Unique identifier for the worker claiming the job
        session: Optional existing session
    
    Returns:
        The claimed Job, or None if no jobs available
    """
    def _claim(sess: Session) -> Optional[Job]:
        # Use raw SQL for the queue operation to ensure FOR UPDATE SKIP LOCKED works
        result = sess.execute(
            text("""
                UPDATE jobs 
                SET status = 'processing',
                    worker_id = :worker_id,
                    started_at = NOW(),
                    stage = 'loading'
                WHERE id = (
                    SELECT id FROM jobs 
                    WHERE status = 'pending'
                      AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                    ORDER BY priority DESC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id
            """),
            {"worker_id": worker_id},
        )
        row = result.fetchone()
        if row is None:
            return None
        
        job_id = row[0]
        job = sess.get(Job, job_id)
        
        logger.info(
            "Worker %s claimed job %s (%s)",
            worker_id, job.id[:8], job.source_filename
        )
        return job
    
    if session is not None:
        return _claim(session)
    else:
        with session_scope() as sess:
            return _claim(sess)


def update_job_stage(
    job_id: str,
    stage: str,
    progress_percent: int = 0,
    session: Optional[Session] = None,
) -> None:
    """Update the current processing stage of a job."""
    def _update(sess: Session) -> None:
        sess.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(stage=stage, progress_percent=progress_percent)
        )
        logger.debug("Job %s stage: %s (%d%%)", job_id[:8], stage, progress_percent)
    
    if session is not None:
        _update(session)
    else:
        with session_scope() as sess:
            _update(sess)


def complete_job(
    job_id: str,
    result: dict,
    output_dir: Optional[str] = None,
    output_formats: Optional[list[str]] = None,
    session: Optional[Session] = None,
) -> None:
    """
    Mark a job as completed with its results.
    
    Args:
        job_id: Job ID
        result: Full transcription result dictionary
        output_dir: Path to output directory
        output_formats: List of output format extensions
        session: Optional existing session
    """
    def _complete(sess: Session) -> None:
        job = sess.get(Job, job_id)
        if job is None:
            raise ValueError(f"Job not found: {job_id}")
        
        # Extract summary from result
        job.status = JobStatus.COMPLETED.value
        job.stage = None
        job.progress_percent = 100
        job.completed_at = datetime.utcnow()
        job.processing_time_seconds = result.get("processing_time")
        job.language = result.get("language")
        job.speakers = result.get("speakers", [])
        job.segment_count = len(result.get("segments", []))
        job.word_count = sum(
            len(seg.get("text", "").split())
            for seg in result.get("segments", [])
        )
        job.realtime_factor = result.get("realtime_factor")
        job.output_dir = output_dir
        job.output_formats = output_formats
        job.result = result
        job.error_message = None
        
        logger.info(
            "Job %s completed: duration=%.1fs, rtf=%.1f, segments=%d, speakers=%d",
            job_id[:8],
            result.get("duration", 0),
            result.get("realtime_factor", 0),
            job.segment_count or 0,
            len(job.speakers or []),
        )
    
    if session is not None:
        _complete(session)
    else:
        with session_scope() as sess:
            _complete(sess)


def fail_job(
    job_id: str,
    error_message: str,
    *,
    retry: bool = True,
    backoff_base_seconds: int = 60,
    session: Optional[Session] = None,
) -> bool:
    """
    Mark a job as failed, optionally scheduling a retry.
    
    Args:
        job_id: Job ID
        error_message: Error message to store
        retry: Whether to retry (if under max_retries)
        backoff_base_seconds: Base for exponential backoff
        session: Optional existing session
    
    Returns:
        True if job will be retried, False if permanently failed
    """
    def _fail(sess: Session) -> bool:
        job = sess.get(Job, job_id)
        if job is None:
            raise ValueError(f"Job not found: {job_id}")
        
        job.error_message = error_message
        job.last_error_at = datetime.utcnow()
        job.stage = None
        job.worker_id = None
        
        if retry and job.retry_count < job.max_retries:
            # Schedule retry with exponential backoff
            job.retry_count += 1
            backoff = backoff_base_seconds * (2 ** (job.retry_count - 1))
            job.next_retry_at = datetime.utcnow() + timedelta(seconds=backoff)
            job.status = JobStatus.PENDING.value
            
            logger.warning(
                "Job %s failed (attempt %d/%d), retry in %ds: %s",
                job_id[:8], job.retry_count, job.max_retries, backoff, error_message
            )
            return True
        else:
            # Permanent failure
            job.status = JobStatus.FAILED.value
            logger.error(
                "Job %s permanently failed after %d attempts: %s",
                job_id[:8], job.retry_count, error_message
            )
            return False
    
    if session is not None:
        return _fail(session)
    else:
        with session_scope() as sess:
            return _fail(sess)


def cancel_job(job_id: str, session: Optional[Session] = None) -> bool:
    """
    Cancel a job.
    
    Only pending jobs can be cancelled. Processing jobs should be
    allowed to complete.
    
    Returns:
        True if cancelled, False if job not found or not cancellable
    """
    def _cancel(sess: Session) -> bool:
        result = sess.execute(
            update(Job)
            .where(Job.id == job_id)
            .where(Job.status == JobStatus.PENDING.value)
            .values(status=JobStatus.CANCELLED.value)
        )
        cancelled = result.rowcount > 0
        if cancelled:
            logger.info("Job %s cancelled", job_id[:8])
        return cancelled
    
    if session is not None:
        return _cancel(session)
    else:
        with session_scope() as sess:
            return _cancel(sess)


# ---------------------------------------------------------------------------
# Job Queries
# ---------------------------------------------------------------------------


def get_job(job_id: str, session: Optional[Session] = None) -> Optional[Job]:
    """Get a job by ID."""
    def _get(sess: Session) -> Optional[Job]:
        return sess.get(Job, job_id)
    
    if session is not None:
        return _get(session)
    else:
        with session_scope() as sess:
            return _get(sess)


def get_pending_jobs(
    limit: int = 100,
    session: Optional[Session] = None,
) -> list[Job]:
    """Get pending jobs ordered by priority and creation time."""
    def _get(sess: Session) -> list[Job]:
        return list(sess.execute(
            select(Job)
            .where(Job.status == JobStatus.PENDING.value)
            .order_by(Job.priority.desc(), Job.created_at.asc())
            .limit(limit)
        ).scalars())
    
    if session is not None:
        return _get(session)
    else:
        with session_scope() as sess:
            return _get(sess)


def get_recent_jobs(
    hours: int = 24,
    limit: int = 100,
    session: Optional[Session] = None,
) -> list[Job]:
    """Get recent jobs within the specified time window."""
    def _get(sess: Session) -> list[Job]:
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        return list(sess.execute(
            select(Job)
            .where(Job.created_at >= cutoff)
            .order_by(Job.created_at.desc())
            .limit(limit)
        ).scalars())
    
    if session is not None:
        return _get(session)
    else:
        with session_scope() as sess:
            return _get(sess)


def get_queue_stats(session: Optional[Session] = None) -> dict:
    """Get queue statistics."""
    def _stats(sess: Session) -> dict:
        result = sess.execute(text("""
            SELECT
                COUNT(*) FILTER (WHERE status = 'pending') AS pending_count,
                COUNT(*) FILTER (WHERE status = 'processing') AS processing_count,
                COUNT(*) FILTER (WHERE status = 'completed') AS completed_count,
                COUNT(*) FILTER (WHERE status = 'failed') AS failed_count,
                COUNT(*) FILTER (WHERE status = 'cancelled') AS cancelled_count,
                COALESCE(SUM(source_duration_seconds) FILTER (WHERE status = 'pending'), 0) AS pending_duration_seconds,
                COALESCE(SUM(source_size_bytes) FILTER (WHERE status = 'pending'), 0) AS pending_size_bytes
            FROM jobs
        """)).fetchone()
        
        return {
            "pending": result[0],
            "processing": result[1],
            "completed": result[2],
            "failed": result[3],
            "cancelled": result[4],
            "pending_duration_seconds": float(result[5]),
            "pending_size_bytes": result[6],
        }
    
    if session is not None:
        return _stats(session)
    else:
        with session_scope() as sess:
            return _stats(sess)


# ---------------------------------------------------------------------------
# Stale Job Recovery
# ---------------------------------------------------------------------------


def recover_stale_jobs(
    stale_threshold_seconds: int = 7200,
    session: Optional[Session] = None,
) -> int:
    """
    Find jobs that have been processing for too long and reset them.
    
    This handles cases where a worker died without properly failing the job.
    
    Args:
        stale_threshold_seconds: How long before a processing job is considered stale
        session: Optional existing session
    
    Returns:
        Number of jobs recovered
    """
    def _recover(sess: Session) -> int:
        cutoff = datetime.utcnow() - timedelta(seconds=stale_threshold_seconds)
        
        result = sess.execute(
            update(Job)
            .where(Job.status == JobStatus.PROCESSING.value)
            .where(Job.started_at < cutoff)
            .values(
                status=JobStatus.PENDING.value,
                worker_id=None,
                stage=None,
                error_message="Job stale - worker may have died",
                last_error_at=datetime.utcnow(),
            )
        )
        
        count = result.rowcount
        if count > 0:
            logger.warning("Recovered %d stale jobs", count)
        return count
    
    if session is not None:
        return _recover(session)
    else:
        with session_scope() as sess:
            return _recover(sess)
