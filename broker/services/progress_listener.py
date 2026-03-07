"""Progress listener - listens to PostgreSQL NOTIFY and updates job_progress table."""

from __future__ import annotations

import asyncio
import json

import asyncpg

from broker.config import get_settings
from broker.log import get_logger

logger = get_logger(__name__)

# Channel name (must match worker's PROGRESS_CHANNEL)
PROGRESS_CHANNEL = "job_progress"


class ProgressListener:
    """Listens for job progress notifications via PostgreSQL LISTEN/NOTIFY.

    When a worker sends a NOTIFY, this listener:
    1. Receives the notification
    2. Updates the job_progress table
    3. The SSE endpoint polls the table and sends updates to clients
    """

    def __init__(self) -> None:
        self._conn: asyncpg.Connection[asyncpg.Record] | None = None
        self._running = False
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()  # Serialize DB writes

    async def start(self) -> None:
        """Start listening for progress notifications."""
        if self._running:
            return

        settings = get_settings()
        dsn = str(settings.database_url)

        logger.info("Starting progress listener", channel=PROGRESS_CHANNEL)

        # Create a dedicated connection for LISTEN (can't use pool connection)
        self._conn = await asyncpg.connect(dsn)
        self._running = True

        # Subscribe to channel
        # Note: asyncpg-stubs uses broader types than our specific implementation
        await self._conn.add_listener(PROGRESS_CHANNEL, self._handle_notification)  # type: ignore[arg-type]

        logger.info("Progress listener started")

    async def stop(self) -> None:
        """Stop listening for progress notifications."""
        if not self._running:
            return

        self._running = False

        if self._conn:
            await self._conn.remove_listener(PROGRESS_CHANNEL, self._handle_notification)  # type: ignore[arg-type]
            await self._conn.close()
            self._conn = None

        logger.info("Progress listener stopped")

    def _handle_notification(
        self,
        connection: asyncpg.Connection[asyncpg.Record],  # noqa: ARG002
        pid: int,  # noqa: ARG002
        channel: str,  # noqa: ARG002
        payload: str,
    ) -> None:
        """Handle incoming notification (sync callback, spawns async task)."""
        # asyncpg calls this synchronously, so we need to spawn an async task
        task = asyncio.create_task(self._process_notification(payload))
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def _process_notification(self, payload: str) -> None:
        """Process a progress notification and update the database."""
        try:
            data = json.loads(payload)
            job_id_raw = data.get("job_id")
            stage = data.get("stage")
            percent = data.get("percent", 0)
            message = data.get("message", "")

            if not job_id_raw or not stage:
                logger.warning("Invalid progress payload", payload=payload)
                return

            # Convert job_id to int (worker sends it as string)
            try:
                job_id = int(job_id_raw)
            except (ValueError, TypeError):
                logger.warning("Invalid job_id in progress payload", job_id=job_id_raw)
                return

            logger.info(
                "Progress received",
                job_id=job_id,
                stage=stage,
                percent=percent,
            )

            # Update job_progress table (upsert)
            # Use lock to serialize writes - asyncpg connection doesn't support concurrent operations
            if self._conn:
                async with self._write_lock:
                    await self._conn.execute(
                        """
                        INSERT INTO job_progress (job_id, stage, percent, message, updated_at)
                        VALUES ($1, $2, $3, $4, NOW())
                        ON CONFLICT (job_id) DO UPDATE SET
                            stage = EXCLUDED.stage,
                            percent = EXCLUDED.percent,
                            message = EXCLUDED.message,
                            updated_at = NOW()
                        """,
                        job_id,
                        stage,
                        percent,
                        message,
                    )

        except json.JSONDecodeError:
            logger.warning("Invalid JSON in progress payload", payload=payload)
        except Exception as e:
            logger.exception("Error processing progress notification", error=str(e))


# Global instance
_listener: ProgressListener | None = None


async def start_progress_listener() -> None:
    """Start the global progress listener."""
    global _listener  # noqa: PLW0603
    if _listener is None:
        _listener = ProgressListener()
    await _listener.start()


async def stop_progress_listener() -> None:
    """Stop the global progress listener."""
    global _listener  # noqa: PLW0603
    if _listener is not None:
        await _listener.stop()
        _listener = None
