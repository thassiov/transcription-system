"""PGQueuer worker entry point with Prometheus metrics."""

import asyncio
import json
import signal
import sys
import time
import uuid

import asyncpg
from aiohttp import web
from pgqueuer import PgQueuer
from pgqueuer.db import AsyncpgDriver
from pgqueuer.models import Job
from prometheus_client import generate_latest

from worker import __version__
from worker.broker_client import BrokerClient
from worker.config import get_settings
from worker.log import configure_logging, get_logger
from worker.metrics import (
    ERRORS_TOTAL,
    JOB_DURATION_SECONDS,
    JOBS_IN_PROGRESS,
    JOBS_PROCESSED_TOTAL,
    init_worker_info,
)
from worker.progress import ProgressReporter
from worker.speaches_client import SpeachesClient
from worker.transcribe import TranscriptionError, process_job

logger = get_logger(__name__)


async def metrics_handler(request: web.Request) -> web.Response:  # noqa: ARG001
    """Prometheus metrics endpoint handler."""
    metrics_output = generate_latest()
    return web.Response(
        body=metrics_output,
        content_type="text/plain",
        charset="utf-8",
    )


async def health_handler(request: web.Request) -> web.Response:  # noqa: ARG001
    """Health check endpoint handler.

    Includes speaches initialization status to help diagnose startup issues.
    """
    settings = get_settings()
    speaches = SpeachesClient(settings.speaches_url)

    # Get speaches status (uses /v1/downloads/status on main port)
    speaches_status = await speaches.get_init_status()

    # Worker is healthy if it can respond
    # But we include speaches status so callers know if jobs can be processed
    worker_ready = speaches_status.get("status") == "ready"

    response = {
        "status": "healthy" if worker_ready else "initializing",
        "version": __version__,
        "speaches": speaches_status,
        "ready_for_jobs": worker_ready,
    }

    return web.Response(
        body=json.dumps(response),
        content_type="application/json",
    )


async def start_metrics_server(port: int = 9090) -> web.AppRunner:
    """Start the metrics HTTP server.

    Args:
        port: Port to listen on

    Returns:
        AppRunner for cleanup
    """
    app = web.Application()
    app.router.add_get("/metrics", metrics_handler)
    app.router.add_get("/health", health_handler)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    logger.info("Metrics server started", port=port)
    return runner


async def create_worker(conn: asyncpg.Connection, db_url: str) -> PgQueuer:
    """Create and configure the PGQueuer worker.

    Args:
        conn: Database connection for PGQueuer
        db_url: Database URL for creating additional connections

    Returns:
        Configured PgQueuer instance
    """
    settings = get_settings()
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
        start_time = time.monotonic()

        log.info("Job picked from queue")
        JOBS_IN_PROGRESS.inc()

        # Parse payload
        try:
            if job.payload is None:
                raise ValueError("Job payload is None")
            payload_str = job.payload.decode() if isinstance(job.payload, bytes) else job.payload
            payload = json.loads(payload_str)
        except (json.JSONDecodeError, AttributeError, ValueError) as e:
            log.error("Invalid job payload", error=str(e))
            JOBS_PROCESSED_TOTAL.labels(status="failed").inc()
            ERRORS_TOTAL.labels(error_type="payload").inc()
            JOBS_IN_PROGRESS.dec()
            raise ValueError(f"Invalid job payload: {e}") from e

        file_id = payload.get("file_id")
        if not file_id:
            JOBS_PROCESSED_TOTAL.labels(status="failed").inc()
            ERRORS_TOTAL.labels(error_type="payload").inc()
            JOBS_IN_PROGRESS.dec()
            raise ValueError("Missing file_id in payload")

        options = {
            "language": payload.get("language", "auto"),
            "diarize": payload.get("diarize", True),
            "output_formats": payload.get("output_formats", ["json", "srt", "txt"]),
        }

        # Create clients
        broker = BrokerClient(settings.broker_url)
        speaches = SpeachesClient(settings.speaches_url, model=settings.whisper_model)

        # Create a separate connection for progress reporting
        # This avoids conflicts with PGQueuer's use of the main connection
        progress_conn = await asyncpg.connect(db_url)
        progress = ProgressReporter(progress_conn, job_id)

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

            duration = time.monotonic() - start_time
            log.info("Job completed successfully", duration_seconds=round(duration, 2))

            JOBS_PROCESSED_TOTAL.labels(status="successful").inc()
            JOB_DURATION_SECONDS.observe(duration)

        except TranscriptionError as e:
            log.error("Transcription failed", error=str(e))
            await progress.failed(str(e))

            JOBS_PROCESSED_TOTAL.labels(status="failed").inc()
            ERRORS_TOTAL.labels(error_type="transcription").inc()
            raise

        except Exception as e:
            log.exception("Unexpected error")
            await progress.failed(f"Unexpected error: {e}")

            JOBS_PROCESSED_TOTAL.labels(status="failed").inc()
            ERRORS_TOTAL.labels(error_type="unknown").inc()
            raise

        finally:
            JOBS_IN_PROGRESS.dec()
            await broker.close()
            await speaches.close()
            await progress_conn.close()

    logger.info("Worker configured, entrypoint registered")
    return pgq


async def run_worker() -> None:
    """Run the worker until interrupted."""
    configure_logging()
    settings = get_settings()

    # Generate worker ID
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    init_worker_info(__version__, worker_id)

    logger.info(
        "Starting Echo Worker",
        worker_id=worker_id,
        version=__version__,
        database=settings.database_url.split("@")[-1],  # Log without password
        broker=settings.broker_url,
        speaches=settings.speaches_url,
        metrics_port=settings.metrics_port,
    )

    # Ensure temp directory exists
    settings.temp_dir.mkdir(parents=True, exist_ok=True)

    # Start metrics server
    metrics_runner = await start_metrics_server(settings.metrics_port)

    # Connect to PostgreSQL
    conn = await asyncpg.connect(settings.database_url)

    try:
        # Create worker
        pgq = await create_worker(conn, settings.database_url)

        # Set up signal handlers for graceful shutdown
        shutdown_requested = False

        def signal_handler() -> None:
            nonlocal shutdown_requested
            logger.info("Shutdown signal received")
            shutdown_requested = True
            # Cancel the run task
            for task in asyncio.all_tasks():
                if task is not asyncio.current_task():
                    task.cancel()

        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, signal_handler)

        logger.info("Worker running, waiting for jobs...")

        # Run continuously
        try:
            await pgq.run()
        except asyncio.CancelledError:
            if shutdown_requested:
                logger.info("Worker cancelled due to shutdown")
            else:
                raise

    finally:
        logger.info("Shutting down...")
        await conn.close()
        await metrics_runner.cleanup()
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
