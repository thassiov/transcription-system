"""Echo Remote Client - Main entry point and CLI."""

import argparse
import asyncio
import sys
from enum import StrEnum
from pathlib import Path

import structlog

from client import __version__
from client.broker_client import BrokerClient, BrokerError
from client.config import Settings, configure, get_settings
from client.extractor import ExtractionError, cleanup_audio, extract_audio
from client.log_setup import setup_logging
from client.organizer import organize_output
from client.registry import FileStatus, Registry
from client.scanner import scan_directory, sync_with_registry

logger = structlog.get_logger(__name__)


class Mode(StrEnum):
    """Client operation modes."""

    SUBMIT_ONLY = "submit-only"
    SYNC = "sync"
    WATCH = "watch"


async def process_file(
    path: Path,
    registry: Registry,
    broker: BrokerClient,
) -> bool:
    """Process a single file: extract, upload, track.

    Args:
        path: Path to media file
        registry: Registry instance
        broker: BrokerClient instance

    Returns:
        True if upload was successful
    """
    log = logger.bind(file=path.name)
    settings = get_settings()

    try:
        # Extract audio
        registry.update_status(path, FileStatus.EXTRACTING)
        log.info("extracting_audio")

        audio_info = await extract_audio(path)
        registry.update_audio(path, audio_info.path, audio_info.duration)

        log.info(
            "extraction_complete",
            duration=round(audio_info.duration, 1),
            size_mb=round(audio_info.size_bytes / 1024 / 1024, 1),
        )

        # Upload to broker
        registry.update_status(path, FileStatus.UPLOADING)
        log.info("uploading_to_broker")

        upload_response = await broker.upload(
            audio_info.path,
            original_name=path.name,
            options={
                "language": "auto",
                "diarize": True,
                "output_formats": settings.output_formats,
            },
        )

        # Update registry with job info (job_id for status, file_id for downloads)
        registry.update_job(
            path, upload_response.job_id, upload_response.file_id, settings.broker_url
        )

        log.info(
            "upload_complete", job_id=upload_response.job_id, file_id=upload_response.file_id
        )

        # Cleanup extracted audio
        await cleanup_audio(audio_info.path)

        return True

    except ExtractionError as e:
        log.error("extraction_failed", error=str(e))
        registry.mark_failed(path, f"Extraction failed: {e}")
        return False

    except BrokerError as e:
        log.error("upload_failed", error=str(e))
        registry.mark_failed(path, f"Upload failed: {e}")
        return False

    except Exception as e:
        log.exception("unexpected_error")
        registry.mark_failed(path, f"Unexpected error: {e}")
        return False


async def check_and_download_results(
    registry: Registry,
    broker: BrokerClient,
) -> tuple[int, int]:
    """Check processing jobs and download completed results.

    Args:
        registry: Registry instance
        broker: BrokerClient instance

    Returns:
        Tuple of (completed_count, failed_count)
    """
    processing = registry.get_by_status(FileStatus.PROCESSING)
    if not processing:
        return 0, 0

    logger.info("checking_job_status", count=len(processing))

    # Batch status check for efficiency
    job_ids = [r.job_id for r in processing if r.job_id]
    if not job_ids:
        return 0, 0

    try:
        statuses = await broker.get_jobs_batch(job_ids)
    except BrokerError as e:
        logger.error("batch_check_failed", error=str(e))
        return 0, 0

    completed = 0
    failed = 0

    for record in processing:
        if not record.job_id or record.job_id not in statuses:
            continue

        job_status = statuses[record.job_id]
        local_path = Path(record.local_path)
        log = logger.bind(file=local_path.name, job_id=record.job_id)

        if job_status.status == "successful":
            log.info("job_completed", downloading=True)
            try:
                result = await broker.download_result(record.job_id)
                output_dir = organize_output(local_path, result)
                registry.mark_completed(local_path, output_dir)
                log.info("results_organized", output_dir=str(output_dir))
                completed += 1
            except (BrokerError, Exception) as e:
                log.error("download_failed", error=str(e))
                registry.mark_failed(local_path, f"Download failed: {e}")
                failed += 1

        elif job_status.status in ("exception", "canceled"):
            error_msg = job_status.error or f"Job {job_status.status}"
            log.error("job_failed", error=error_msg)
            registry.mark_failed(local_path, error_msg)
            failed += 1

        else:
            # Still processing
            log.debug(
                "job_in_progress",
                status=job_status.status,
                stage=job_status.stage,
                percent=job_status.percent,
            )

    return completed, failed


async def run_submit_only(registry: Registry, broker: BrokerClient) -> int:
    """Run in submit-only mode: process files and exit.

    Args:
        registry: Registry instance
        broker: BrokerClient instance

    Returns:
        Exit code (0 for success)
    """
    settings = get_settings()

    # Scan directory
    files = scan_directory(settings.data_dir)
    logger.info("scan_complete", total_files=len(files))

    # Sync with registry
    to_process, _ = sync_with_registry(files, registry)

    if not to_process:
        logger.info("nothing_to_process")
        return 0

    logger.info("processing_files", count=len(to_process))

    # Process files (extract and upload)
    success = 0
    failed = 0

    for i, path in enumerate(to_process, 1):
        logger.info("processing_file", index=i, total=len(to_process), file=path.name)
        if await process_file(path, registry, broker):
            success += 1
        else:
            failed += 1

    logger.info("submit_complete", success=success, failed=failed)
    return 0 if failed == 0 else 1


async def run_sync(registry: Registry, broker: BrokerClient) -> int:
    """Run in sync mode: process files and wait for results.

    Args:
        registry: Registry instance
        broker: BrokerClient instance

    Returns:
        Exit code (0 for success)
    """
    settings = get_settings()

    # First, submit any new files
    await run_submit_only(registry, broker)

    # Then poll for results
    logger.info("waiting_for_results")

    while True:
        # Check for completed jobs
        completed, failed = await check_and_download_results(registry, broker)

        if completed > 0 or failed > 0:
            logger.info("results_processed", completed=completed, failed=failed)

        # Check if we're done
        processing_count = registry.count_by_status(FileStatus.PROCESSING)
        if processing_count == 0:
            logger.info("all_jobs_complete")
            break

        logger.debug("jobs_remaining", count=processing_count)
        await asyncio.sleep(settings.poll_interval)

    # Final stats
    stats = registry.get_stats()
    logger.info(
        "sync_complete",
        completed=stats.get("completed", 0),
        failed=stats.get("failed", 0),
    )

    return 0 if stats.get("failed", 0) == 0 else 1


async def run_watch(registry: Registry, broker: BrokerClient) -> int:
    """Run in watch mode: continuously process new files.

    Args:
        registry: Registry instance
        broker: BrokerClient instance

    Returns:
        Exit code (0 for success)
    """
    settings = get_settings()
    logger.info("starting_watch_mode", data_dir=str(settings.data_dir))

    try:
        while True:
            # Scan for new files
            files = scan_directory(settings.data_dir)
            to_process, _ = sync_with_registry(files, registry)

            # Process new files
            for path in to_process:
                await process_file(path, registry, broker)

            # Check for completed jobs
            await check_and_download_results(registry, broker)

            # Wait before next scan
            await asyncio.sleep(settings.poll_interval)

    except asyncio.CancelledError:
        logger.info("watch_mode_stopped")
        return 0


async def async_main(mode: Mode) -> int:
    """Async main entry point.

    Args:
        mode: Operation mode

    Returns:
        Exit code
    """
    settings = get_settings()

    # Initialize registry
    registry = Registry()

    # Connect to broker
    async with BrokerClient() as broker:
        # Health check
        if not await broker.health_check():
            logger.error("broker_unreachable", url=settings.broker_url)
            return 1

        logger.info(
            "connected_to_broker",
            url=settings.broker_url,
            mode=mode.value,
        )

        # Print registry stats
        stats = registry.get_stats()
        logger.info(
            "registry_status",
            pending=stats.get("pending", 0),
            processing=stats.get("processing", 0),
            completed=stats.get("completed", 0),
            failed=stats.get("failed", 0),
        )

        # Run in selected mode
        if mode == Mode.SUBMIT_ONLY:
            return await run_submit_only(registry, broker)
        if mode == Mode.SYNC:
            return await run_sync(registry, broker)
        if mode == Mode.WATCH:
            return await run_watch(registry, broker)
        logger.error("unknown_mode", mode=mode)
        return 1


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="echo-client",
        description="Echo Remote Client - Batch transcription from local files",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    # Mode selection (mutually exclusive)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--submit-only",
        action="store_true",
        help="Submit files and exit immediately",
    )
    mode_group.add_argument(
        "--sync",
        action="store_true",
        default=True,
        help="Submit files and wait for results (default)",
    )
    mode_group.add_argument(
        "--watch",
        action="store_true",
        help="Watch for new files continuously",
    )

    # Configuration overrides
    parser.add_argument(
        "--broker-url",
        type=str,
        help="Broker API URL",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Directory to scan for files",
    )
    parser.add_argument(
        "--registry-dir",
        type=Path,
        help="Directory for registry database",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        help="Seconds between status checks",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log level",
    )
    parser.add_argument(
        "--json-logs",
        action="store_true",
        help="Output logs in JSON format",
    )

    return parser.parse_args()


def main() -> int:
    """Main entry point."""
    args = parse_args()

    # Determine mode
    if args.submit_only:
        mode = Mode.SUBMIT_ONLY
    elif args.watch:
        mode = Mode.WATCH
    else:
        mode = Mode.SYNC

    # Build settings overrides
    overrides = {}
    if args.broker_url:
        overrides["broker_url"] = args.broker_url
    if args.data_dir:
        overrides["data_dir"] = args.data_dir
    if args.registry_dir:
        overrides["registry_dir"] = args.registry_dir
    if args.poll_interval:
        overrides["poll_interval"] = args.poll_interval
    if args.log_level:
        overrides["log_level"] = args.log_level

    # Apply settings overrides
    if overrides:
        configure(Settings(**overrides))

    # Setup logging
    setup_logging(
        level=args.log_level,
        json_output=args.json_logs,
    )

    # Run
    try:
        return asyncio.run(async_main(mode))
    except KeyboardInterrupt:
        logger.info("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
