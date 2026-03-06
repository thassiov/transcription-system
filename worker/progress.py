"""Progress reporting via PostgreSQL NOTIFY."""

from __future__ import annotations

import json

import asyncpg

from worker.logging import get_logger

logger = get_logger(__name__)

# Progress channel name
PROGRESS_CHANNEL = "job_progress"


class ProgressReporter:
    """Reports job progress via PostgreSQL NOTIFY.

    The broker listens on the 'job_progress' channel and updates the
    job_progress table + broadcasts to SSE clients.
    """

    def __init__(self, conn: asyncpg.Connection, job_id: str) -> None:  # type: ignore[type-arg]
        self.conn = conn
        self.job_id = job_id
        self._last_percent = -1

    async def report(
        self,
        stage: str,
        percent: int,
        message: str | None = None,
    ) -> None:
        """Send a progress update via NOTIFY.

        Args:
            stage: Current processing stage (downloading, transcribing, diarizing, etc.)
            percent: Progress percentage (0-100)
            message: Optional status message
        """
        # Avoid spamming identical updates
        if percent == self._last_percent and stage != "complete":
            return
        self._last_percent = percent

        payload = json.dumps({
            "job_id": self.job_id,
            "stage": stage,
            "percent": percent,
            "message": message or "",
        })

        # NOTIFY doesn't support parameterized queries, so we need to escape the payload
        # We use PostgreSQL's quote_literal equivalent
        escaped_payload = payload.replace("'", "''")
        await self.conn.execute(
            f"NOTIFY {PROGRESS_CHANNEL}, '{escaped_payload}'"
        )

        logger.info(
            "Progress update",
            job_id=self.job_id,
            stage=stage,
            percent=percent,
            message=message or "",
        )

    async def downloading(self, percent: int = 0) -> None:
        """Report download progress."""
        await self.report("downloading", percent, "Downloading audio from broker")

    async def transcribing(self, percent: int, message: str | None = None) -> None:
        """Report transcription progress."""
        await self.report(
            "transcribing",
            10 + int(percent * 0.5),  # 10-60%
            message or f"Transcribing: {percent}%",
        )

    async def diarizing(self, percent: int = 0) -> None:
        """Report diarization progress."""
        await self.report(
            "diarizing",
            60 + int(percent * 0.3),  # 60-90%
            "Identifying speakers",
        )

    async def uploading(self) -> None:
        """Report upload progress."""
        await self.report("uploading", 95, "Uploading results")

    async def complete(self) -> None:
        """Report job completion."""
        await self.report("complete", 100, "Transcription complete")

    async def failed(self, error: str) -> None:
        """Report job failure."""
        await self.report("failed", 0, error)
