"""Job management service - database operations for jobs."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from pgqueuer import AsyncpgDriver, Queries

from broker.database import fetch_all, fetch_one, fetch_val, get_transaction
from broker.log import get_logger
from broker.models import (
    FileSource,
    JobBatchStatus,
    JobDetail,
    JobProgress,
    JobStage,
    JobStatus,
    JobSummary,
    QueueStats,
    UploadOptions,
)

if TYPE_CHECKING:
    from uuid import UUID

logger = get_logger(__name__)


class JobNotFoundError(Exception):
    """Job not found in database."""


class JobService:
    """Service for job database operations.

    Manages jobs in both PGQueuer tables and Echo-specific tables.
    """

    async def create_job(
        self,
        file_id: UUID,
        original_name: str,
        duration_seconds: float | None,
        source: FileSource,
        options: UploadOptions,
        source_path: str | None = None,
        source_client_id: str | None = None,
    ) -> int:
        """Create a new job.

        Creates records in:
        - files: File metadata
        - pgqueuer: Job queue (via PGQueuer enqueue)
        - job_metadata: Extended job info (linked to PGQueuer job)
        - job_progress: Initial progress state

        Args:
            file_id: File ID in storage
            original_name: Original filename
            duration_seconds: Audio duration (if known)
            source: How the file was submitted
            options: Processing options
            source_path: Original path (for directory watch)
            source_client_id: Client identifier (for remote client)

        Returns:
            The PGQueuer job ID (integer)
        """
        log = logger.bind(file_id=str(file_id))

        async with get_transaction() as conn:
            # Insert file record first
            await conn.execute(
                """
                INSERT INTO files (
                    id, original_name, source, source_path, source_client_id,
                    audio_duration_seconds
                ) VALUES ($1, $2, $3, $4, $5, $6)
                """,
                file_id,
                original_name,
                source.value,
                source_path,
                source_client_id,
                duration_seconds,
            )

            # Enqueue job in PGQueuer using the Queries API
            # This returns the auto-generated integer job ID
            # Note: output_formats may be strings (if use_enum_values=True) or enums
            output_fmts = [
                fmt.value if hasattr(fmt, "value") else fmt
                for fmt in options.output_formats
            ]
            payload = {
                "file_id": str(file_id),
                "language": options.language,
                "diarize": options.diarize,
                "output_formats": output_fmts,
            }

            # Note: PoolConnectionProxy implements Connection interface but stubs don't reflect this
            driver = AsyncpgDriver(conn)  # type: ignore[arg-type]
            queries = Queries(driver)
            job_ids = await queries.enqueue(
                entrypoint="transcribe",
                payload=json.dumps(payload).encode(),
                priority=options.priority,
            )
            pgq_job_id = cast("int", job_ids[0])  # Get the integer job ID

            log = log.bind(job_id=pgq_job_id)

            # Insert job metadata with the PGQueuer job ID
            await conn.execute(
                """
                INSERT INTO job_metadata (
                    job_id, file_id, language, diarize, priority, output_formats
                ) VALUES ($1, $2, $3, $4, $5, $6)
                """,
                pgq_job_id,
                file_id,
                options.language,
                options.diarize,
                options.priority,
                output_fmts,  # Use already-converted list
            )

            # Insert initial progress
            await conn.execute(
                """
                INSERT INTO job_progress (job_id, stage, percent, message)
                VALUES ($1, $2, $3, $4)
                """,
                pgq_job_id,
                JobStage.QUEUED.value,
                0,
                "Waiting in queue",
            )

        log.info("Job created", source=source.value)
        return pgq_job_id

    async def get_job(self, job_id: int) -> JobDetail:
        """Get full job details.

        Args:
            job_id: Job ID

        Returns:
            JobDetail with all information

        Raises:
            JobNotFoundError: If job not found
        """
        # Query that checks both active queue and completed jobs
        # PGQueuer removes jobs after completion, so we need to check the log
        row = await fetch_one(
            """
            WITH job_status AS (
                -- First try active queue
                SELECT id AS job_id, status, created AS created_at
                FROM pgqueuer
                WHERE id = $1
                UNION ALL
                -- Then check log for completed/failed jobs (most recent status)
                SELECT job_id, status, created AS created_at
                FROM pgqueuer_log
                WHERE job_id = $1
                ORDER BY created_at DESC
                LIMIT 1
            )
            SELECT
                js.job_id,
                js.status,
                js.created_at,
                jm.file_id,
                f.original_name,
                f.audio_duration_seconds AS duration_seconds,
                jm.language,
                jm.diarize,
                jm.priority,
                jm.output_formats,
                jm.started_at,
                jm.completed_at,
                jm.processing_time_seconds,
                jm.error_message,
                jr.result_json
            FROM job_status js
            JOIN job_metadata jm ON js.job_id = jm.job_id
            JOIN files f ON jm.file_id = f.id
            LEFT JOIN job_results jr ON js.job_id = jr.job_id
            LIMIT 1
            """,
            job_id,
        )

        if row is None:
            raise JobNotFoundError(f"Job not found: {job_id}")

        # Build outputs dict if job completed
        outputs = None
        file_id = row["file_id"]
        if row["status"] == "successful":
            outputs = {
                fmt: f"/files/{file_id}/result?format={fmt}"
                for fmt in (row["output_formats"] or ["json", "srt", "txt"])
            }

        # Parse result if available
        result = None
        if row["result_json"]:
            result_data = row["result_json"]
            # Handle both dict (from JSONB) and string (from JSON)
            if isinstance(result_data, str):
                result_data = json.loads(result_data)
            result = {
                "language_detected": result_data.get("language"),
                "speakers": result_data.get("speakers", []),
                "word_count": result_data.get("word_count", 0),
                "segment_count": len(result_data.get("segments", [])),
            }

        return JobDetail(
            job_id=row["job_id"],
            file_id=file_id,
            status=JobStatus(row["status"]),
            original_name=row["original_name"],
            duration_seconds=row["duration_seconds"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            processing_time_seconds=row["processing_time_seconds"],
            options=UploadOptions(
                language=row["language"],
                diarize=row["diarize"],
                priority=row["priority"],
                output_formats=row["output_formats"] or [],
            ),
            result=result,
            outputs=outputs,
            error_message=row["error_message"],
        )

    async def list_jobs(
        self,
        status: JobStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[JobSummary], int]:
        """List jobs with optional filtering.

        Args:
            status: Filter by status
            limit: Max results
            offset: Pagination offset

        Returns:
            Tuple of (jobs, total_count)
        """
        # Build query
        where_clause = ""
        params: list[Any] = []

        if status:
            where_clause = "WHERE pq.status = $1"
            params.append(status.value)

        # Get total count
        count_query = f"""
            SELECT COUNT(*)
            FROM pgqueuer pq
            JOIN job_metadata jm ON pq.id = jm.job_id
            {where_clause}
        """
        total = await fetch_val(count_query, *params)

        # Get jobs
        param_offset = len(params)
        jobs_query = f"""
            SELECT
                pq.id AS job_id,
                pq.status,
                pq.created AS created_at,
                f.original_name,
                f.audio_duration_seconds AS duration_seconds,
                jm.completed_at,
                jm.processing_time_seconds
            FROM pgqueuer pq
            JOIN job_metadata jm ON pq.id = jm.job_id
            JOIN files f ON jm.file_id = f.id
            {where_clause}
            ORDER BY pq.created DESC
            LIMIT ${param_offset + 1} OFFSET ${param_offset + 2}
        """
        params.extend([limit, offset])
        rows = await fetch_all(jobs_query, *params)

        jobs = [
            JobSummary(
                job_id=row["job_id"],
                status=JobStatus(row["status"]),
                original_name=row["original_name"],
                duration_seconds=row["duration_seconds"],
                created_at=row["created_at"],
                completed_at=row["completed_at"],
                processing_time_seconds=row["processing_time_seconds"],
            )
            for row in rows
        ]

        return jobs, total or 0

    async def get_batch_status(self, job_ids: list[int]) -> dict[str, JobBatchStatus]:
        """Get status of multiple jobs at once.

        Args:
            job_ids: List of job IDs

        Returns:
            Dict mapping job_id string to status
        """
        # Query both active queue and completed jobs log
        # PGQueuer moves completed jobs to pgqueuer_log after completion
        rows = await fetch_all(
            """
            WITH active_jobs AS (
                -- Jobs currently in the queue
                SELECT id AS job_id, status
                FROM pgqueuer
                WHERE id = ANY($1)
            ),
            completed_jobs AS (
                -- Completed/failed jobs (get most recent status per job)
                SELECT DISTINCT ON (job_id) job_id, status
                FROM pgqueuer_log
                WHERE job_id = ANY($1)
                ORDER BY job_id, created DESC
            ),
            job_statuses AS (
                SELECT * FROM active_jobs
                UNION ALL
                SELECT * FROM completed_jobs
            )
            SELECT
                js.job_id,
                js.status,
                jp.stage,
                jp.percent,
                jm.completed_at
            FROM job_statuses js
            LEFT JOIN job_progress jp ON js.job_id = jp.job_id
            LEFT JOIN job_metadata jm ON js.job_id = jm.job_id
            """,
            job_ids,
        )

        result = {}
        for row in rows:
            job_id_str = str(row["job_id"])
            # If job appears in both tables, prefer the completed status
            if job_id_str in result:
                existing = result[job_id_str]
                if existing.status in (JobStatus.SUCCESSFUL, JobStatus.EXCEPTION):
                    continue
            result[job_id_str] = JobBatchStatus(
                status=JobStatus(row["status"]),
                stage=JobStage(row["stage"]) if row["stage"] else None,
                percent=row["percent"],
                completed_at=row["completed_at"],
            )

        return result

    async def cancel_job(self, job_id: int) -> JobStatus:
        """Cancel a job.

        Only queued or picked jobs can be cancelled.

        Args:
            job_id: Job ID

        Returns:
            New job status

        Raises:
            JobNotFoundError: If job not found
            ValueError: If job cannot be cancelled
        """
        log = logger.bind(job_id=str(job_id))

        async with get_transaction() as conn:
            # Get current status
            row = await conn.fetchrow(
                "SELECT status FROM pgqueuer WHERE id = $1",
                job_id,
            )

            if row is None:
                raise JobNotFoundError(f"Job not found: {job_id}")

            current_status = row["status"]

            if current_status in ("successful", "exception", "canceled"):
                raise ValueError(f"Cannot cancel job with status: {current_status}")

            # Update status
            await conn.execute(
                "UPDATE pgqueuer SET status = 'canceled' WHERE id = $1",
                job_id,
            )

            # Update progress
            await conn.execute(
                """
                UPDATE job_progress
                SET stage = $2, percent = 0, message = $3
                WHERE job_id = $1
                """,
                job_id,
                JobStage.FAILED.value,
                "Cancelled by user",
            )

        log.info("Job cancelled", previous_status=current_status)
        return JobStatus.CANCELED

    async def get_progress(self, job_id: int) -> JobProgress:
        """Get current job progress.

        Args:
            job_id: Job ID

        Returns:
            Current progress

        Raises:
            JobNotFoundError: If job not found
        """
        row = await fetch_one(
            """
            SELECT job_id, stage, percent, message, updated_at
            FROM job_progress
            WHERE job_id = $1
            """,
            job_id,
        )

        if row is None:
            raise JobNotFoundError(f"Job not found: {job_id}")

        return JobProgress(
            job_id=row["job_id"],
            stage=JobStage(row["stage"]),
            percent=row["percent"],
            message=row["message"],
            updated_at=row["updated_at"],
        )

    async def update_progress(
        self,
        job_id: int,
        stage: JobStage,
        percent: int,
        message: str | None = None,
    ) -> None:
        """Update job progress.

        Called by progress listener when receiving NOTIFY events.

        Args:
            job_id: Job ID
            stage: Current stage
            percent: Completion percentage
            message: Optional status message
        """
        from broker.database import execute

        await execute(
            """
            INSERT INTO job_progress (job_id, stage, percent, message)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (job_id) DO UPDATE SET
                stage = EXCLUDED.stage,
                percent = EXCLUDED.percent,
                message = EXCLUDED.message,
                updated_at = NOW()
            """,
            job_id,
            stage.value,
            percent,
            message,
        )

    async def mark_started(self, job_id: int) -> None:
        """Mark a job as started.

        Args:
            job_id: Job ID
        """
        from broker.database import execute

        await execute(
            """
            UPDATE job_metadata
            SET started_at = NOW()
            WHERE job_id = $1
            """,
            job_id,
        )

    async def mark_completed(
        self,
        job_id: int,
        result: dict[str, Any],
        processing_time: float,
    ) -> None:
        """Mark a job as completed.

        Args:
            job_id: Job ID
            result: Transcription result
            processing_time: Processing time in seconds
        """
        log = logger.bind(job_id=str(job_id))

        async with get_transaction() as conn:
            # Update job metadata
            await conn.execute(
                """
                UPDATE job_metadata
                SET completed_at = NOW(),
                    processing_time_seconds = $2,
                    result_language = $3,
                    result_speakers = $4,
                    result_segment_count = $5,
                    result_word_count = $6
                WHERE job_id = $1
                """,
                job_id,
                processing_time,
                result.get("language"),
                result.get("speakers", []),
                len(result.get("segments", [])),
                result.get("word_count", 0),
            )

            # Get file_id for results
            file_id = await conn.fetchval(
                "SELECT file_id FROM job_metadata WHERE job_id = $1",
                job_id,
            )

            # Insert results
            await conn.execute(
                """
                INSERT INTO job_results (job_id, file_id, result_json, language, speakers,
                    word_count, segment_count, duration_seconds)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                job_id,
                file_id,
                json.dumps(result),
                result.get("language"),
                result.get("speakers", []),
                result.get("word_count", 0),
                len(result.get("segments", [])),
                result.get("duration", 0),
            )

            # Update progress
            await conn.execute(
                """
                UPDATE job_progress
                SET stage = $2, percent = 100, message = $3
                WHERE job_id = $1
                """,
                job_id,
                JobStage.COMPLETE.value,
                "Transcription complete",
            )

        log.info(
            "Job completed",
            processing_time=processing_time,
            word_count=result.get("word_count", 0),
        )

    async def mark_failed(self, job_id: int, error: str) -> None:
        """Mark a job as failed.

        Args:
            job_id: Job ID
            error: Error message
        """
        log = logger.bind(job_id=str(job_id))

        async with get_transaction() as conn:
            await conn.execute(
                """
                UPDATE job_metadata
                SET error_message = $2
                WHERE job_id = $1
                """,
                job_id,
                error,
            )

            await conn.execute(
                """
                UPDATE job_progress
                SET stage = $2, percent = 0, message = $3
                WHERE job_id = $1
                """,
                job_id,
                JobStage.FAILED.value,
                error,
            )

        log.error("Job failed", error=error)

    async def get_queue_stats(self) -> QueueStats:
        """Get queue statistics.

        Returns:
            Current queue stats
        """
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        row = await fetch_one(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'queued') AS pending,
                COUNT(*) FILTER (WHERE status = 'picked') AS processing,
                COUNT(*) FILTER (
                    WHERE status = 'successful'
                    AND created >= $1
                ) AS completed_today,
                COUNT(*) FILTER (
                    WHERE status = 'exception'
                    AND created >= $1
                ) AS failed_today
            FROM pgqueuer
            WHERE entrypoint = 'transcribe'
            """,
            today,
        )

        return QueueStats(
            pending=row["pending"] if row else 0,
            processing=row["processing"] if row else 0,
            completed_today=row["completed_today"] if row else 0,
            failed_today=row["failed_today"] if row else 0,
        )

    async def cleanup_old_progress(self, older_than: timedelta = timedelta(hours=24)) -> int:
        """Clean up old progress records.

        Args:
            older_than: Delete records older than this

        Returns:
            Number of records deleted
        """
        result = await fetch_val(
            "SELECT cleanup_old_progress($1)",
            older_than,
        )
        return result or 0

    async def get_job_id_by_file_id(self, file_id: UUID) -> int | None:
        """Get job ID (PGQueuer integer ID) for a file.

        Args:
            file_id: File UUID

        Returns:
            Job ID (integer) or None if not found
        """
        result = await fetch_val(
            "SELECT job_id FROM job_metadata WHERE file_id = $1",
            file_id,
        )
        return cast("int | None", result)


# Global instance
_job_service: JobService | None = None


def get_job_service() -> JobService:
    """Get the global job service instance."""
    global _job_service  # noqa: PLW0603
    if _job_service is None:
        _job_service = JobService()
    return _job_service
