"""
Celery client for dispatching transcription jobs.

This module allows the orchestrator to dispatch jobs to workers via Celery,
while maintaining backward compatibility with the HTTP API approach.

Usage:
    from celery_client import CeleryDispatcher
    
    dispatcher = CeleryDispatcher()
    if dispatcher.available:
        task_id = dispatcher.dispatch_job(job_id, file_path, options)
    else:
        # Fall back to HTTP API
        ...
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Celery app import
# ---------------------------------------------------------------------------

_celery_available = False
_app = None

try:
    # Add whisper-server to path for celery_app import
    whisper_server_path = Path(__file__).parent.parent / "whisper-server"
    if whisper_server_path.exists():
        sys.path.insert(0, str(whisper_server_path))
    
    from celery import Celery
    from celery_app import app as celery_app
    
    _app = celery_app
    _celery_available = True
    logger.info("Celery client loaded successfully")
except ImportError as e:
    logger.warning("Celery not available: %s", e)


class CeleryDispatcher:
    """
    Dispatches transcription jobs via Celery.
    
    This class provides a high-level interface for sending jobs to workers.
    It handles:
    - Checking Celery availability
    - Dispatching tasks
    - Tracking task IDs
    - Querying task status
    """
    
    def __init__(self):
        self._enabled = _celery_available and os.environ.get("USE_CELERY", "true").lower() == "true"
    
    @property
    def available(self) -> bool:
        """Check if Celery is available and enabled."""
        if not self._enabled:
            return False
        
        # Try to ping the broker
        try:
            if _app:
                # This doesn't actually connect, just checks config
                return bool(_app.conf.broker_url)
        except Exception:
            pass
        
        return False
    
    def dispatch_job(
        self,
        job_id: str,
        file_path: str,
        options: Optional[dict] = None,
    ) -> Optional[str]:
        """
        Dispatch a transcription job to a worker.
        
        Args:
            job_id: Job ID from the database
            file_path: Path to the audio/video file
            options: Transcription options
        
        Returns:
            Celery task ID if dispatched, None if failed
        """
        if not self.available:
            logger.warning("Celery not available, cannot dispatch job")
            return None
        
        try:
            # Import task here to avoid circular imports
            from tasks import transcribe_file
            
            # Send task to queue
            result = transcribe_file.apply_async(
                kwargs={
                    "job_id": job_id,
                    "file_path": file_path,
                    "options": options or {},
                },
                task_id=f"transcribe-{job_id}",  # Use job_id as part of task_id
            )
            
            logger.info(
                "Dispatched job %s to Celery (task_id=%s)",
                job_id[:8], result.id
            )
            return result.id
            
        except Exception as e:
            logger.error("Failed to dispatch job via Celery: %s", e)
            return None
    
    def get_task_status(self, task_id: str) -> Optional[dict]:
        """
        Get the status of a Celery task.
        
        Args:
            task_id: Celery task ID
        
        Returns:
            Task status dictionary or None if not found
        """
        if not self.available or not _app:
            return None
        
        try:
            result = _app.AsyncResult(task_id)
            return {
                "task_id": task_id,
                "status": result.status,
                "ready": result.ready(),
                "successful": result.successful() if result.ready() else None,
                "result": result.result if result.ready() else None,
            }
        except Exception as e:
            logger.error("Failed to get task status: %s", e)
            return None
    
    def revoke_task(self, task_id: str, terminate: bool = False) -> bool:
        """
        Revoke (cancel) a Celery task.
        
        Args:
            task_id: Celery task ID
            terminate: If True, terminate the task even if running
        
        Returns:
            True if revoked successfully
        """
        if not self.available or not _app:
            return False
        
        try:
            _app.control.revoke(task_id, terminate=terminate)
            logger.info("Revoked task %s", task_id)
            return True
        except Exception as e:
            logger.error("Failed to revoke task: %s", e)
            return False
    
    def get_active_tasks(self) -> list[dict]:
        """
        Get list of active tasks across all workers.
        
        Returns:
            List of active task info dictionaries
        """
        if not self.available or not _app:
            return []
        
        try:
            inspect = _app.control.inspect()
            active = inspect.active()
            
            if not active:
                return []
            
            tasks = []
            for worker_name, worker_tasks in active.items():
                for task in worker_tasks:
                    tasks.append({
                        "worker": worker_name,
                        "task_id": task.get("id"),
                        "name": task.get("name"),
                        "args": task.get("args"),
                        "kwargs": task.get("kwargs"),
                    })
            return tasks
            
        except Exception as e:
            logger.error("Failed to get active tasks: %s", e)
            return []
    
    def get_worker_stats(self) -> dict[str, Any]:
        """
        Get statistics about connected workers.
        
        Returns:
            Dictionary of worker stats
        """
        if not self.available or not _app:
            return {}
        
        try:
            inspect = _app.control.inspect()
            stats = inspect.stats()
            return stats or {}
        except Exception as e:
            logger.error("Failed to get worker stats: %s", e)
            return {}
