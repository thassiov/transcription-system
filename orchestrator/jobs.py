"""
Job management for the orchestrator.

This module provides orchestrator-specific job operations that build on
the shared database module. It handles:
- Creating jobs from discovered files
- Updating job status as processing progresses
- Completing jobs with output files
- Fallback to local tracking if database is unavailable
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Try to import shared database module
# Falls back to in-memory tracking if unavailable
_db_available = False
try:
    import sys
    # Add parent directory to path for shared module
    sys.path.insert(0, str(Path(__file__).parent.parent))
    
    from shared import (
        Job,
        JobStatus,
        check_connection,
        complete_job as db_complete_job,
        create_job as db_create_job,
        fail_job as db_fail_job,
        find_duplicate_job,
        get_job,
        get_pending_jobs,
        get_queue_stats,
        get_recent_jobs,
        init_db,
        session_scope,
        update_job_stage,
    )
    _db_available = True
    logger.info("Database module loaded successfully")
except ImportError as e:
    logger.warning("Database module not available, using in-memory tracking: %s", e)
    Job = None
    JobStatus = None


class JobManager:
    """
    Manages transcription jobs with optional database persistence.
    
    Falls back to in-memory tracking if database is unavailable, maintaining
    backward compatibility with v1 behavior.
    """
    
    def __init__(self, config: dict):
        self.config = config
        self._use_db = False
        self._local_jobs: dict[str, dict] = {}  # Fallback in-memory storage
        
        # Check if database is explicitly disabled in config
        db_config = config.get("database", {})
        if db_config.get("enabled") is False:
            logger.info("Database disabled in config, using in-memory job tracking")
            return
        
        # Try to connect to database
        if _db_available:
            try:
                if check_connection():
                    self._use_db = True
                    logger.info("Connected to database, using PostgreSQL for job tracking")
                    # Initialize database schema if needed
                    init_db()
                else:
                    logger.warning("Database unreachable, using in-memory job tracking")
            except Exception as e:
                logger.warning("Database connection failed: %s", e)
    
    @property
    def database_available(self) -> bool:
        """Check if database is currently available."""
        return self._use_db and _db_available and check_connection()
    
    def create_job(
        self,
        source_path: str,
        *,
        priority: int = 0,
        options: Optional[dict] = None,
    ) -> Optional[str]:
        """
        Create a new transcription job.
        
        Args:
            source_path: Path to the source audio/video file
            priority: Job priority (-100 to 100)
            options: Transcription options
        
        Returns:
            Job ID if created, None if duplicate or error
        """
        path = Path(source_path)
        
        if not path.exists():
            logger.error("Source file not found: %s", source_path)
            return None
        
        # Calculate checksum for deduplication
        checksum = self._calculate_checksum(path)
        
        if self._use_db:
            try:
                # Check for duplicates
                existing = find_duplicate_job(checksum)
                if existing:
                    logger.info(
                        "Duplicate file detected: %s (existing job %s, status=%s)",
                        path.name, existing.id[:8], existing.status
                    )
                    return None
                
                # Get duration estimate
                duration = self._estimate_duration(path)
                
                # Merge default options with provided options
                default_opts = self.config.get("transcription", {})
                merged_opts = {
                    "diarize": default_opts.get("diarize", True),
                    "language": default_opts.get("language", "auto"),
                    "mode": default_opts.get("mode", "batch"),
                    **(options or {}),
                }
                
                job = db_create_job(
                    source_path=str(path.resolve()),
                    priority=priority,
                    options=merged_opts,
                    calculate_checksum=False,  # We already calculated it
                )
                
                # Update with additional info
                with session_scope() as session:
                    db_job = session.get(Job, job.id)
                    db_job.source_checksum = checksum
                    db_job.source_duration_seconds = duration
                
                logger.info(
                    "Created job %s for %s (duration=%.1fs, priority=%d)",
                    job.id[:8], path.name, duration or 0, priority
                )
                return job.id
                
            except Exception as e:
                logger.error("Failed to create database job: %s", e)
                # Fall through to local tracking
        
        # Fallback: local in-memory tracking
        job_id = checksum[:12]  # Use checksum prefix as ID
        if job_id in self._local_jobs:
            logger.info("Duplicate file detected (local): %s", path.name)
            return None
        
        self._local_jobs[job_id] = {
            "id": job_id,
            "source_path": str(path.resolve()),
            "source_filename": path.name,
            "source_checksum": checksum,
            "status": "pending",
            "created_at": datetime.utcnow().isoformat(),
            "options": options or {},
        }
        logger.info("Created local job %s for %s", job_id, path.name)
        return job_id
    
    def start_job(self, job_id: str, worker_id: str = "orchestrator") -> bool:
        """Mark a job as started (processing)."""
        if self._use_db:
            try:
                with session_scope() as session:
                    job = session.get(Job, job_id)
                    if job:
                        job.status = JobStatus.PROCESSING.value
                        job.worker_id = worker_id
                        job.started_at = datetime.utcnow()
                        job.stage = "uploading"
                        return True
            except Exception as e:
                logger.error("Failed to start job in database: %s", e)
        
        # Fallback
        if job_id in self._local_jobs:
            self._local_jobs[job_id]["status"] = "processing"
            self._local_jobs[job_id]["started_at"] = datetime.utcnow().isoformat()
            return True
        return False
    
    def update_stage(self, job_id: str, stage: str, progress: int = 0) -> None:
        """Update the current processing stage."""
        if self._use_db:
            try:
                update_job_stage(job_id, stage, progress)
                return
            except Exception as e:
                logger.error("Failed to update job stage: %s", e)
        
        # Fallback
        if job_id in self._local_jobs:
            self._local_jobs[job_id]["stage"] = stage
            self._local_jobs[job_id]["progress"] = progress
    
    def complete_job(
        self,
        job_id: str,
        result: dict,
        output_dir: Optional[str] = None,
        output_formats: Optional[list[str]] = None,
    ) -> bool:
        """Mark a job as completed with its results."""
        if self._use_db:
            try:
                db_complete_job(
                    job_id=job_id,
                    result=result,
                    output_dir=output_dir,
                    output_formats=output_formats,
                )
                return True
            except Exception as e:
                logger.error("Failed to complete job in database: %s", e)
        
        # Fallback
        if job_id in self._local_jobs:
            self._local_jobs[job_id]["status"] = "completed"
            self._local_jobs[job_id]["completed_at"] = datetime.utcnow().isoformat()
            self._local_jobs[job_id]["result"] = result
            return True
        return False
    
    def fail_job(self, job_id: str, error: str, retry: bool = True) -> bool:
        """Mark a job as failed, optionally scheduling retry."""
        if self._use_db:
            try:
                return db_fail_job(job_id, error, retry=retry)
            except Exception as e:
                logger.error("Failed to fail job in database: %s", e)
        
        # Fallback
        if job_id in self._local_jobs:
            self._local_jobs[job_id]["status"] = "failed"
            self._local_jobs[job_id]["error"] = error
            return False
        return False
    
    def get_job(self, job_id: str) -> Optional[dict]:
        """Get job by ID."""
        if self._use_db:
            try:
                job = get_job(job_id)
                if job:
                    return job.to_dict()
            except Exception as e:
                logger.error("Failed to get job from database: %s", e)
        
        return self._local_jobs.get(job_id)
    
    def get_queue_stats(self) -> dict:
        """Get queue statistics."""
        if self._use_db:
            try:
                return get_queue_stats()
            except Exception as e:
                logger.error("Failed to get queue stats: %s", e)
        
        # Fallback
        stats = {
            "pending": 0,
            "processing": 0,
            "completed": 0,
            "failed": 0,
            "cancelled": 0,
        }
        for job in self._local_jobs.values():
            status = job.get("status", "pending")
            if status in stats:
                stats[status] += 1
        return stats
    
    def get_pending_jobs(self, limit: int = 100) -> list[dict]:
        """Get pending jobs."""
        if self._use_db:
            try:
                jobs = get_pending_jobs(limit=limit)
                return [j.to_dict() for j in jobs]
            except Exception as e:
                logger.error("Failed to get pending jobs: %s", e)
        
        # Fallback
        return [
            j for j in self._local_jobs.values()
            if j.get("status") == "pending"
        ][:limit]
    
    def get_recent_jobs(self, limit: int = 50) -> list[dict]:
        """Get recent jobs for dashboard."""
        if self._use_db:
            try:
                jobs = get_recent_jobs(hours=24, limit=limit)
                return [j.to_dict() for j in jobs]
            except Exception as e:
                logger.error("Failed to get recent jobs: %s", e)
        
        # Fallback
        jobs = sorted(
            self._local_jobs.values(),
            key=lambda j: j.get("created_at", ""),
            reverse=True,
        )
        return jobs[:limit]
    
    def is_duplicate(self, source_path: str) -> bool:
        """Check if a file has already been processed or is pending."""
        path = Path(source_path)
        if not path.exists():
            return False
        
        checksum = self._calculate_checksum(path)
        
        if self._use_db:
            try:
                existing = find_duplicate_job(checksum)
                return existing is not None
            except Exception as e:
                logger.error("Failed to check duplicate: %s", e)
        
        # Fallback: check local jobs
        for job in self._local_jobs.values():
            if job.get("source_checksum") == checksum:
                return True
        return False
    
    def _calculate_checksum(self, path: Path, block_size: int = 65536) -> str:
        """Calculate SHA256 checksum of a file."""
        sha256 = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(block_size), b""):
                sha256.update(block)
        return sha256.hexdigest()
    
    def _estimate_duration(self, path: Path) -> Optional[float]:
        """Estimate audio/video duration using ffprobe."""
        try:
            result = subprocess.run(
                [
                    "ffprobe", "-v", "quiet", "-print_format", "json",
                    "-show_format", str(path),
                ],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0:
                info = json.loads(result.stdout)
                return float(info["format"]["duration"])
        except Exception:
            pass
        
        # Fallback: rough estimate (1 GB ≈ 1 hour)
        try:
            return path.stat().st_size / (1024 ** 3) * 3600
        except OSError:
            return None
