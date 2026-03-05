"""PGQueuer worker entry point."""

import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import Any

import asyncpg
from pgqueuer import PgQueuer
from pgqueuer.db import AsyncpgDriver
from pgqueuer.models import Job

from worker.broker_client import BrokerClient
from worker.config import get_settings
from worker.logging import configure_logging, get_logger
from worker.progress import ProgressReporter
from worker.speaches_client import SpeachesClient
from worker.transcribe import TranscriptionError, process_job

logger = get_logger(__name__)


async def create_worker() -> PgQueuer:
    """Create and configure the PGQueuer worker.

    Returns:
        Configured PgQueuer instance
    """
    configure_logging()
    settings = get_settings()

    logger.info(
        "Starting Echo Worker",
        database=settings.database_url.split("@")[-1],  # Log without password
        broker=settings.broker_url,
        speaches=settings.speaches_url,
    )

    # Ensure temp directory exists
    settings.temp_dir.mkdir(parents=True, exist_ok=True)

    # Connect to PostgreSQL
    conn = await asyncpg.connect(settings.database_url)
    driver = AsyncpgDriver(conn)

    # Create PGQueuer instance
    pgq = PgQueuer(driver)

    # Register the transcribe entrypoint
    @pgq.entrypoint("transcribe")
    async def transcribe_entrypoint(job: Job) -> None:
        """Process a transcription job.

        This entrypoint is called by PGQueuer when a job is picked from the queue.
        The job payload contains file_id and options.
        """
        job_id = str(job.id)
        log = logger.bind(job_id=job_id)

        log.info("Job picked from queue")

        # Parse payload
        try:
            payload = json.loads(job.payload.decode() if isinstance(job.payload, bytes) else job.payload)
        except (json.JSONDecodeError, AttributeError) as e:
            log.error("Invalid job payload", error=str(e))
            raise ValueError(f"Invalid job payload: {e}") from e

        file_id = payload.get("file_id")
        if not file_id:
            raise ValueError("Missing file_id in payload")

        options = {
            "language": payload.get("language", "auto"),
            "diarize": payload.get("diarize", True),
            "output_formats": payload.get("output_formats", ["json", "srt", "txt"]),
        }

        # Create clients
        broker = BrokerClient(settings.broker_url)
        speaches = SpeachesClient(settings.speaches_url, model=settings.whisper_model)
        progress = ProgressReporter(conn, job_id)

        try:
            # Process the job
            await process_job(
                job_id=job_id,
                file_id=file_id,
                options=options,
                broker=broker,
                speaches=speaches,
                progress=progress,
                temp_dir=settings.temp_dir,
            )

            log.info("Job completed successfully")

        except TranscriptionError as e:
            log.error("Transcription failed", error=str(e))
            await progress.failed(str(e))
            raise

        except Exception as e:
            log.exception("Unexpected error")
            await progress.failed(f"Unexpected error: {e}")
            raise

        finally:
            await broker.close()
            await speaches.close()

    logger.info("Worker configured, entrypoint registered")
    return pgq


async def run_worker() -> None:
    """Run the worker until interrupted."""
    pgq = await create_worker()

    # Set up signal handlers for graceful shutdown
    stop_event = asyncio.Event()

    def signal_handler() -> None:
        logger.info("Shutdown signal received")
        stop_event.set()

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, signal_handler)

    logger.info("Worker running, waiting for jobs...")

    try:
        # Run until stop event is set
        await pgq.run(stop_event=stop_event)
    finally:
        logger.info("Worker stopped")


def main() -> None:
    """Entry point for the worker."""
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        logger.exception("Worker crashed", error=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
