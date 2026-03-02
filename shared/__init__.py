"""Shared modules for the transcription system."""

from shared.db import (
    check_connection,
    close_connections,
    get_engine,
    get_session,
    init_db,
    session_scope,
)
from shared.jobs import (
    cancel_job,
    claim_next_job,
    complete_job,
    create_job,
    fail_job,
    find_duplicate_job,
    get_job,
    get_pending_jobs,
    get_queue_stats,
    get_recent_jobs,
    recover_stale_jobs,
    update_job_stage,
)
from shared.models import Job, JobStatus, Setting, Worker, WorkerStatus

__all__ = [
    # Database
    "check_connection",
    "close_connections",
    "get_engine",
    "get_session",
    "init_db",
    "session_scope",
    # Job operations
    "cancel_job",
    "claim_next_job",
    "complete_job",
    "create_job",
    "fail_job",
    "find_duplicate_job",
    "get_job",
    "get_pending_jobs",
    "get_queue_stats",
    "get_recent_jobs",
    "recover_stale_jobs",
    "update_job_stage",
    # Models
    "Job",
    "JobStatus",
    "Setting",
    "Worker",
    "WorkerStatus",
]
