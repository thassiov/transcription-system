"""
Celery application configuration for the transcription worker.

This configures Celery to use PostgreSQL as both broker and result backend.
For the transcription workload (jobs taking minutes, not milliseconds),
PostgreSQL is perfectly adequate and simplifies the architecture.

Environment variables:
    DATABASE_URL: Full PostgreSQL connection URL
    
    Or individual components:
    POSTGRES_HOST: Database host (default: postgres.grid.local)
    POSTGRES_PORT: Database port (default: 5432)
    POSTGRES_DB: Database name (default: transcription)
    POSTGRES_USER: Database user (default: transcription)
    POSTGRES_PASSWORD: Database password
    
    WORKER_CONCURRENCY: Number of concurrent tasks (default: 1 for single GPU)
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from celery import Celery

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Database URL construction
# ---------------------------------------------------------------------------


def _get_database_url() -> str:
    """Build database URL from environment variables."""
    if url := os.environ.get("DATABASE_URL"):
        return url

    host = os.environ.get("POSTGRES_HOST", "postgres.grid.local")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "transcription")
    user = os.environ.get("POSTGRES_USER", "transcription")
    password = os.environ.get("POSTGRES_PASSWORD", "")

    if not password:
        # Try to read from credentials file
        creds_file = Path.home() / ".config" / "grid" / "credentials.env"
        if creds_file.exists():
            for line in creds_file.read_text().splitlines():
                if line.startswith("TRANSCRIPTION_DB_PASSWORD="):
                    password = line.split("=", 1)[1].strip().strip('"\'')
                    break

    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


# ---------------------------------------------------------------------------
# Celery App
# ---------------------------------------------------------------------------

# Get database URL
_db_url = _get_database_url()

# Celery broker URL (SQLAlchemy format for PostgreSQL)
_broker_url = f"sqla+{_db_url}"

# Result backend URL (db+ format for PostgreSQL)
_result_backend = f"db+{_db_url}"

# Create Celery app
app = Celery("transcription")

app.conf.update(
    # Broker and backend
    broker_url=_broker_url,
    result_backend=_result_backend,
    
    # Task settings
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    
    # Concurrency - single GPU means single task at a time
    worker_concurrency=int(os.environ.get("WORKER_CONCURRENCY", "1")),
    worker_prefetch_multiplier=1,  # Don't prefetch, we're slow
    
    # Long-running task settings
    task_track_started=True,
    task_time_limit=7200,           # 2 hour hard limit
    task_soft_time_limit=3600,      # 1 hour soft limit (raises SoftTimeLimitExceeded)
    
    # Reliability
    task_acks_late=True,            # ACK only after task completes
    task_reject_on_worker_lost=True,  # Requeue if worker dies mid-task
    
    # Events for monitoring (Flower)
    worker_send_task_events=True,
    task_send_sent_event=True,
    
    # Result expiration (keep results for 24 hours)
    result_expires=86400,
    
    # Task routes (all transcription tasks go to 'transcription' queue)
    task_routes={
        "worker.tasks.*": {"queue": "transcription"},
    },
    
    # Default queue
    task_default_queue="transcription",
)

# Log configuration (masked password)
_safe_url = _db_url
if "@" in _safe_url:
    pre, post = _safe_url.split("@", 1)
    if ":" in pre:
        proto_user = pre.rsplit(":", 1)[0]
        _safe_url = f"{proto_user}:***@{post}"
logger.info("Celery configured with broker: sqla+%s", _safe_url)
