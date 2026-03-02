"""
Celery tasks for transcription.

This module defines the Celery tasks that workers execute. The main task
is `transcribe_file` which:
1. Downloads/accesses the file from the shared path
2. Runs transcription via the existing transcribe.py module
3. Updates job status in PostgreSQL
4. Handles retries and local fallback storage
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from celery import Task
from celery.exceptions import SoftTimeLimitExceeded

from celery_app import app
from transcribe import clear_gpu_memory, get_system_info, is_oom_error, transcribe_audio

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Directory for storing results locally if database is unreachable
PENDING_RESULTS_DIR = Path(os.environ.get("PENDING_RESULTS_DIR", "/data/pending_results"))

# Worker identification
WORKER_ID = os.environ.get(
    "WORKER_ID",
    f"worker-{socket.gethostname()}-{os.getpid()}"
)

# ---------------------------------------------------------------------------
# Database operations (imported from shared module)
# ---------------------------------------------------------------------------

# Try to import shared database module
_db_available = False
try:
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from shared import (
        Job,
        JobStatus,
        Worker,
        complete_job as db_complete_job,
        fail_job as db_fail_job,
        get_job,
        session_scope,
        update_job_stage,
    )
    from shared.db import check_connection
    _db_available = True
    logger.info("Database module loaded successfully")
except ImportError as e:
    logger.warning("Database module not available: %s", e)


def _update_worker_stats(
    jobs_completed: int = 0,
    jobs_failed: int = 0,
    audio_seconds: float = 0,
    processing_seconds: float = 0,
) -> None:
    """Update worker statistics in database."""
    if not _db_available:
        return
    try:
        with session_scope() as session:
            worker = session.get(Worker, WORKER_ID)
            if worker:
                worker.jobs_completed += jobs_completed
                worker.jobs_failed += jobs_failed
                worker.total_audio_seconds += audio_seconds
                worker.total_processing_seconds += processing_seconds
                worker.last_heartbeat = datetime.utcnow()
    except Exception as e:
        logger.error("Failed to update worker stats: %s", e)


def _register_worker() -> None:
    """Register this worker in the database."""
    if not _db_available:
        return
    try:
        info = get_system_info()
        with session_scope() as session:
            worker = session.get(Worker, WORKER_ID)
            if worker is None:
                worker = Worker(
                    id=WORKER_ID,
                    hostname=socket.gethostname(),
                    status="idle",
                    gpu_name=info.get("gpu"),
                    gpu_vram_bytes=info.get("vram_total_bytes"),
                    model_loaded=info.get("model"),
                )
                session.add(worker)
            else:
                worker.status = "idle"
                worker.last_heartbeat = datetime.utcnow()
                worker.gpu_name = info.get("gpu")
                worker.gpu_vram_bytes = info.get("vram_total_bytes")
        logger.info("Worker registered: %s", WORKER_ID)
    except Exception as e:
        logger.error("Failed to register worker: %s", e)


def _set_worker_status(status: str, job_id: Optional[str] = None) -> None:
    """Update worker status in database."""
    if not _db_available:
        return
    try:
        with session_scope() as session:
            worker = session.get(Worker, WORKER_ID)
            if worker:
                worker.status = status
                worker.current_job_id = job_id
                worker.last_heartbeat = datetime.utcnow()
    except Exception as e:
        logger.error("Failed to update worker status: %s", e)


# ---------------------------------------------------------------------------
# Local fallback storage
# ---------------------------------------------------------------------------


def _store_result_locally(job_id: str, result: dict) -> Path:
    """Store transcription result locally when database is unreachable."""
    PENDING_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = PENDING_RESULTS_DIR / f"{job_id}.json"
    path.write_text(json.dumps({
        "job_id": job_id,
        "result": result,
        "worker_id": WORKER_ID,
        "stored_at": datetime.utcnow().isoformat(),
    }, indent=2))
    logger.warning("Stored result locally (DB unreachable): %s", path)
    return path


def _load_pending_result(path: Path) -> Optional[dict]:
    """Load a pending result from local storage."""
    try:
        return json.loads(path.read_text())
    except Exception as e:
        logger.error("Failed to load pending result %s: %s", path, e)
        return None


# ---------------------------------------------------------------------------
# Celery Tasks
# ---------------------------------------------------------------------------


class TranscriptionTask(Task):
    """Base task class with common error handling."""
    
    autoretry_for = (Exception,)
    retry_backoff = True
    retry_backoff_max = 3600  # Max 1 hour between retries
    retry_jitter = True
    max_retries = 5
    
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """Called when task fails after all retries."""
        job_id = kwargs.get("job_id") or (args[0] if args else None)
        logger.error(
            "Task %s permanently failed for job %s: %s",
            task_id, job_id, exc
        )
        if job_id and _db_available:
            try:
                db_fail_job(job_id, str(exc), retry=False)
            except Exception as e:
                logger.error("Failed to mark job as failed: %s", e)
        _set_worker_status("idle")
    
    def on_success(self, retval, task_id, args, kwargs):
        """Called when task succeeds."""
        _set_worker_status("idle")


@app.task(bind=True, base=TranscriptionTask)
def transcribe_file(
    self,
    job_id: str,
    file_path: str,
    options: Optional[dict] = None,
) -> dict:
    """
    Transcribe an audio/video file.
    
    This is the main Celery task. It:
    1. Updates job status to 'processing'
    2. Runs transcription
    3. Stores result in database (or locally if DB unreachable)
    4. Handles retries on failure
    
    Args:
        job_id: Job ID from the database
        file_path: Path to the audio/video file
        options: Transcription options (diarize, language, mode)
    
    Returns:
        Transcription result dictionary
    """
    options = options or {}
    diarize = options.get("diarize", True)
    language = options.get("language")
    mode = options.get("mode", "batch")
    align = mode != "stt"
    
    if language == "auto":
        language = None
    
    logger.info(
        "Starting transcription: job=%s file=%s diarize=%s language=%s mode=%s",
        job_id[:8] if job_id else "N/A",
        Path(file_path).name,
        diarize,
        language or "auto",
        mode,
    )
    
    # Update worker and job status
    _set_worker_status("busy", job_id)
    
    if _db_available and job_id:
        try:
            update_job_stage(job_id, "loading", 0)
        except Exception as e:
            logger.warning("Failed to update job stage: %s", e)
    
    # Stage callback for progress updates
    def on_stage(stage: str) -> None:
        logger.info("Stage: %s", stage)
        if _db_available and job_id:
            try:
                update_job_stage(job_id, stage)
            except Exception as e:
                logger.warning("Failed to update stage: %s", e)
    
    try:
        # Run transcription
        result = transcribe_audio(
            file_path,
            diarize=diarize,
            language=language,
            align=align,
            status_callback=on_stage,
        )
        
        logger.info(
            "Transcription complete: duration=%.1fs rtf=%.1f segments=%d",
            result.get("duration", 0),
            result.get("realtime_factor", 0),
            len(result.get("segments", [])),
        )
        
        # Store result in database
        if _db_available and job_id:
            try:
                db_complete_job(job_id, result)
                _update_worker_stats(
                    jobs_completed=1,
                    audio_seconds=result.get("duration", 0),
                    processing_seconds=result.get("processing_time", 0),
                )
            except Exception as e:
                logger.error("Failed to store result in DB: %s", e)
                # Fall back to local storage
                _store_result_locally(job_id, result)
        elif job_id:
            # Database not available, store locally
            _store_result_locally(job_id, result)
        
        return result
        
    except SoftTimeLimitExceeded:
        logger.error("Soft time limit exceeded for job %s", job_id)
        if _db_available and job_id:
            db_fail_job(job_id, "Soft time limit exceeded (1 hour)")
        raise
        
    except Exception as exc:
        if is_oom_error(exc):
            logger.error("CUDA OOM during transcription - clearing GPU memory")
            clear_gpu_memory()
        
        logger.error("Transcription failed: %s", exc, exc_info=True)
        
        # Update job status
        if _db_available and job_id:
            try:
                # Let Celery handle retry logic, but record the error
                update_job_stage(job_id, "error")
            except Exception:
                pass
        
        _update_worker_stats(jobs_failed=1)
        raise


@app.task
def sync_pending_results() -> dict:
    """
    Sync locally stored results to database.
    
    This task runs periodically to upload results that were stored
    locally when the database was unreachable.
    
    Returns:
        Summary of sync operation
    """
    if not _db_available:
        logger.warning("Database not available, skipping sync")
        return {"synced": 0, "failed": 0, "pending": 0}
    
    if not PENDING_RESULTS_DIR.exists():
        return {"synced": 0, "failed": 0, "pending": 0}
    
    synced = 0
    failed = 0
    pending_files = list(PENDING_RESULTS_DIR.glob("*.json"))
    
    for path in pending_files:
        data = _load_pending_result(path)
        if data is None:
            failed += 1
            continue
        
        try:
            job_id = data["job_id"]
            result = data["result"]
            db_complete_job(job_id, result)
            path.unlink()
            synced += 1
            logger.info("Synced pending result: %s", job_id[:8])
        except Exception as e:
            logger.error("Failed to sync result %s: %s", path.name, e)
            failed += 1
    
    return {
        "synced": synced,
        "failed": failed,
        "pending": len(pending_files) - synced - failed,
    }


@app.task
def worker_heartbeat() -> dict:
    """
    Send worker heartbeat to database.
    
    This task runs periodically to update the worker's last_heartbeat
    timestamp, allowing the orchestrator to detect dead workers.
    
    Returns:
        Worker info
    """
    info = get_system_info()
    
    if _db_available:
        try:
            with session_scope() as session:
                worker = session.get(Worker, WORKER_ID)
                if worker:
                    worker.last_heartbeat = datetime.utcnow()
                    worker.gpu_vram_bytes = info.get("vram_total_bytes")
                    worker.model_loaded = info.get("model")
        except Exception as e:
            logger.error("Failed to send heartbeat: %s", e)
    
    return {
        "worker_id": WORKER_ID,
        "timestamp": datetime.utcnow().isoformat(),
        **info,
    }


# ---------------------------------------------------------------------------
# Celery Beat Schedule (Periodic Tasks)
# ---------------------------------------------------------------------------

app.conf.beat_schedule = {
    # Sync pending results every 5 minutes
    "sync-pending-results": {
        "task": "tasks.sync_pending_results",
        "schedule": 300.0,
    },
    # Worker heartbeat every 30 seconds
    "worker-heartbeat": {
        "task": "tasks.worker_heartbeat",
        "schedule": 30.0,
    },
}


# ---------------------------------------------------------------------------
# Worker Signals
# ---------------------------------------------------------------------------

from celery.signals import worker_ready, worker_shutdown


@worker_ready.connect
def on_worker_ready(**kwargs):
    """Called when worker is ready to accept tasks."""
    logger.info("Worker ready: %s", WORKER_ID)
    _register_worker()


@worker_shutdown.connect
def on_worker_shutdown(**kwargs):
    """Called when worker is shutting down."""
    logger.info("Worker shutting down: %s", WORKER_ID)
    _set_worker_status("offline")
