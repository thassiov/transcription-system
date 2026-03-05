"""
Transcription Orchestrator

Watches directories for new media files and sends them to the whisper server.

Key improvements over original:
- C5:  _is_file_stable no longer blocks the main loop (pre-filter pass)
- M15: in-flight tracking prevents duplicate submissions during long transcriptions
- M17: per-file attempt counter + exponential backoff prevents infinite retries
- Structured JSON logging for Loki

v2 additions:
- PostgreSQL job tracking via JobManager (with fallback to in-memory)
- Checksum-based deduplication
- Job status persisted across restarts
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Set

import yaml

from audio import prepare_audio_for_transcription
from client import WhisperClient
from dashboard import metrics, metrics_lock, run_dashboard, scan_directory_status, update_state, set_orchestrator
from formatter import save_all_formats
from jobs import JobManager

# v2: Optional Celery dispatcher
try:
    from celery_client import CeleryDispatcher
    _celery_dispatcher = CeleryDispatcher()
except ImportError:
    _celery_dispatcher = None

# ---------------------------------------------------------------------------
# Logging — structured JSON for Loki
# ---------------------------------------------------------------------------


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.utcfromtimestamp(record.created).isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _setup_logging(config: dict) -> None:
    log_cfg = config.get("logging", {})
    level = getattr(logging, log_cfg.get("level", "INFO").upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    handlers: list[logging.Handler] = [handler]
    if log_file := log_cfg.get("file"):
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file))
    logging.basicConfig(level=level, handlers=handlers)


logger = logging.getLogger(__name__)

# Maximum number of consecutive failures before a file is permanently skipped.
_MAX_FAILURES = 5
# Base delay for exponential back-off (seconds).
_BACKOFF_BASE = 60


class TranscriptionOrchestrator:
    """Watches directories for new files and orchestrates transcription."""

    def __init__(self, config_path: str) -> None:
        self.config = self._load_config(config_path)
        self.client = self._create_client()
        
        # v2: Job manager for PostgreSQL-backed job tracking
        self.job_manager = JobManager(self.config)
        
        # v2: Celery dispatcher for async job dispatch (optional)
        # If enabled and available, jobs are dispatched via Celery instead of HTTP
        self._use_celery = (
            self.config.get("celery", {}).get("enabled", False)
            and _celery_dispatcher is not None
            and _celery_dispatcher.available
        )
        if self._use_celery:
            logger.info("Celery dispatch enabled")
        else:
            logger.info("Using HTTP dispatch (Celery disabled or unavailable)")

        # Files that have been successfully processed (or permanently failed).
        # Still used for marker file tracking alongside database.
        self.processed_files: Set[str] = set()
        # Files currently being uploaded/transcribed — avoids duplicate submissions (M15).
        self._in_flight: Set[str] = set()
        self._in_flight_lock = threading.Lock()
        # Per-file failure counters for back-off (M17).
        # Note: In v2, retry logic is handled by the database, but we keep this
        # for backward compatibility when database is unavailable.
        self._failure_counts: dict[str, int] = {}
        self._next_retry_at: dict[str, float] = {}
        
        # Current job tracking
        self.current_file: Optional[str] = None
        self.current_job_id: Optional[str] = None
        self.current_start_time: Optional[datetime] = None

        self._load_processed_files()

    # ------------------------------------------------------------------
    # Config & client
    # ------------------------------------------------------------------

    def _load_config(self, path: str) -> dict:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Config not found: {p}")
        config = yaml.safe_load(p.read_text())
        logger.info("Loaded config from %s", p)
        return config

    def _create_client(self) -> WhisperClient:
        srv = self.config.get("whisper_server", {})
        return WhisperClient(
            server_url=srv.get("url", "http://localhost:9000"),
            timeout=srv.get("timeout", 3600),
            retry_attempts=srv.get("retry_attempts", 3),
            retry_delay=srv.get("retry_delay", 30),
        )

    # ------------------------------------------------------------------
    # Processed-file tracking
    # ------------------------------------------------------------------

    def _marker_path(self, file_path: Path) -> Path:
        ext = self.config.get("processing", {}).get("marker_extension", ".transcribed")
        return file_path.with_suffix(file_path.suffix + ext)

    def _load_processed_files(self) -> None:
        dirs = self.config.get("watch", {}).get("directories") or []
        marker_ext = self.config.get("processing", {}).get("marker_extension", ".transcribed")
        for d in dirs:
            dp = Path(d)
            if not dp.exists():
                continue
            for marker in dp.rglob(f"*{marker_ext}"):
                original = marker.with_suffix("")
                if original.suffix:
                    self.processed_files.add(str(original))
        logger.info("Found %d previously processed file(s)", len(self.processed_files))

    def _mark_processed(self, file_path: Path, result: dict) -> None:
        marker_data = {
            "processed_at": datetime.now().isoformat(),
            "duration": result.get("duration"),
            "language": result.get("language"),
            "speakers": result.get("speakers", []),
            "processing_time": result.get("processing_time"),
        }
        self._marker_path(file_path).write_text(yaml.dump(marker_data), encoding="utf-8")
        self.processed_files.add(str(file_path))

    # ------------------------------------------------------------------
    # File stability check (non-blocking — C5)
    # The orchestrator calls this in a pre-filter pass before processing;
    # it sleeps briefly but is NOT called from the hot path while processing
    # is queued, so it no longer blocks the entire loop.
    # ------------------------------------------------------------------

    def _is_file_stable(self, file_path: Path) -> bool:
        stable_secs = self.config.get("processing", {}).get("stable_seconds", 5)
        try:
            s1 = file_path.stat()
            time.sleep(stable_secs)
            s2 = file_path.stat()
            return s1.st_size == s2.st_size and s1.st_mtime == s2.st_mtime
        except OSError:
            return False

    # ------------------------------------------------------------------
    # File filtering
    # ------------------------------------------------------------------

    def _should_process(self, file_path: Path) -> bool:
        extensions = self.config.get("watch", {}).get("extensions", [])
        if file_path.suffix.lower() not in extensions:
            return False
        for pattern in self.config.get("watch", {}).get("ignore", []):
            if re.match(pattern, file_path.name):
                return False
        if self.config.get("processing", {}).get("skip_existing", True):
            # Check marker file first (fast)
            if self._marker_path(file_path).exists():
                return False
            if str(file_path) in self.processed_files:
                return False
            # v2: Check database for duplicates (by checksum)
            if self.job_manager.is_duplicate(str(file_path)):
                logger.debug("File already in database: %s", file_path.name)
                return False
        with self._in_flight_lock:
            if str(file_path) in self._in_flight:
                return False
        # Back-off: skip if we failed too recently.
        key = str(file_path)
        if key in self._next_retry_at:
            if time.monotonic() < self._next_retry_at[key]:
                return False
        return True

    # ------------------------------------------------------------------
    # Output path
    # ------------------------------------------------------------------

    def _output_base(self, source: Path) -> Path:
        out = self.config.get("output", {})
        if out.get("mode") == "custom_folder":
            folder = Path(out.get("custom_folder", "/tmp/transcriptions"))
            folder.mkdir(parents=True, exist_ok=True)
            return folder / source.stem
        return source.with_suffix("")

    # ------------------------------------------------------------------
    # Dashboard helpers
    # ------------------------------------------------------------------

    def _estimate_duration(self, file_path: Path) -> float:
        """Rough estimate: 1 GB ≈ 1 hour. Use ffprobe when available."""
        try:
            import subprocess
            result = subprocess.run(
                [
                    "ffprobe", "-v", "quiet", "-print_format", "json",
                    "-show_format", str(file_path),
                ],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0:
                info = json.loads(result.stdout)
                return float(info["format"]["duration"])
        except Exception:
            pass
        try:
            return file_path.stat().st_size / (1024 ** 3) * 3600
        except OSError:
            return 3600

    def _update_dashboard(self) -> None:
        dir_status = scan_directory_status(self.config)
        server_status = self.client.health_check()
        current_progress = 0
        if self.current_file and self.current_start_time:
            elapsed = (datetime.now() - self.current_start_time).total_seconds()
            estimated = self._estimate_duration(Path(self.current_file)) * (10 / 60)
            current_progress = min(95, int(elapsed / estimated * 100)) if estimated > 0 else 0
        
        # v2: Get queue stats from database
        queue_stats = self.job_manager.get_queue_stats()
        
        update_state(
            current_file=Path(self.current_file).name if self.current_file else None,
            current_job_id=self.current_job_id,
            current_progress=current_progress,
            current_start_time=self.current_start_time.isoformat() if self.current_start_time else None,
            current_duration=self._estimate_duration(Path(self.current_file)) if self.current_file else None,
            pending_files=dir_status.get("pending", []),
            pending_count=dir_status.get("pending_count", 0),
            completed_files=dir_status.get("completed", []),
            completed_count=dir_status.get("completed_count", 0),
            failed_files=[],
            server_status=server_status,
            pending=dir_status.get("pending", []),
            completed=dir_status.get("completed", []),
            # v2: Queue stats from database
            queue_stats=queue_stats,
            database_available=self.job_manager.database_available,
        )

    # ------------------------------------------------------------------
    # Core processing
    # ------------------------------------------------------------------

    def process_file(self, file_path: Path) -> bool:
        """
        Process a file for transcription.
        
        If Celery is enabled, dispatches to the worker queue and returns immediately.
        Otherwise, uses HTTP API and waits for completion.
        """
        if self._use_celery:
            return self._dispatch_celery(file_path)
        else:
            return self._process_http(file_path)
    
    def _dispatch_celery(self, file_path: Path) -> bool:
        """Dispatch job via Celery (async, returns immediately)."""
        key = str(file_path)
        
        # v2: Create job in database
        job_id = self.job_manager.create_job(
            str(file_path),
            options=self.config.get("transcription", {}),
        )
        
        if job_id is None:
            logger.info("Skipping %s (duplicate or job creation failed)", file_path.name)
            return False
        
        # Dispatch to Celery
        task_id = _celery_dispatcher.dispatch_job(
            job_id=job_id,
            file_path=str(file_path),
            options=self.config.get("transcription", {}),
        )
        
        if task_id:
            logger.info(
                "Dispatched job %s to Celery (task=%s): %s",
                job_id[:8], task_id[:8], file_path.name
            )
            with metrics_lock:
                metrics["files_sent_total"] += 1
            return True
        else:
            logger.error("Failed to dispatch job %s to Celery", job_id[:8])
            self.job_manager.fail_job(job_id, "Celery dispatch failed", retry=False)
            return False
    
    def _process_http(self, file_path: Path) -> bool:
        """Process file via HTTP API (synchronous)."""
        key = str(file_path)
        audio_path: Optional[Path] = None
        audio_is_temp = False

        # Mark as in-flight immediately to prevent duplicate submissions (M15).
        with self._in_flight_lock:
            self._in_flight.add(key)

        logger.info("Processing: %s", file_path)
        self.current_file = key
        self.current_start_time = datetime.now()
        file_size = file_path.stat().st_size
        
        # v2: Create job in database
        job_id = self.job_manager.create_job(
            str(file_path),
            options=self.config.get("transcription", {}),
        )
        
        if job_id is None:
            # Duplicate detected or creation failed
            logger.info("Skipping %s (duplicate or job creation failed)", file_path.name)
            with self._in_flight_lock:
                self._in_flight.discard(key)
            return False
        
        self.current_job_id = job_id
        self.job_manager.start_job(job_id)
        self._update_dashboard()

        def on_upload_progress(sent: int, total: int) -> None:
            update_state(upload_bytes_sent=sent, upload_bytes_total=total, whisper_state="uploading")
            self.job_manager.update_stage(job_id, "uploading", int(sent / total * 100) if total > 0 else 0)

        def on_stage_change(stage: str) -> None:
            self.job_manager.update_stage(job_id, stage)
            update_state(whisper_stage=stage)

        try:
            trans_cfg = self.config.get("transcription", {})
            diarize = trans_cfg.get("diarize", True)
            language = trans_cfg.get("language") or None
            if language == "auto":
                language = None

            # v3: Extract audio before sending to worker
            # This reduces upload size significantly for video files
            self.job_manager.update_stage(job_id, "extracting")
            update_state(whisper_stage="extracting")
            
            audio_path, audio_is_temp = prepare_audio_for_transcription(file_path)
            audio_size = audio_path.stat().st_size
            
            if audio_is_temp:
                logger.info(
                    "Extracted audio: %s -> %s (%.1f MB -> %.1f MB, %.1fx smaller)",
                    file_path.name, audio_path.name,
                    file_size / 1_048_576, audio_size / 1_048_576,
                    file_size / audio_size if audio_size > 0 else 0,
                )

            with metrics_lock:
                metrics["files_sent_total"] += 1
                metrics["bytes_sent_total"] += audio_size  # Track actual bytes sent

            # Update job stage to "transcribing" before calling the worker
            self.job_manager.update_stage(job_id, "transcribing")
            
            result = self.client.transcribe(
                str(audio_path),  # Send extracted audio, not original file
                diarize=diarize,
                language=language,
                progress_callback=on_upload_progress,
            )

            if not result.get("success"):
                raise RuntimeError(result.get("error", "Unknown transcription error"))

            with metrics_lock:
                metrics["files_completed_total"] += 1
                metrics["audio_seconds_total"] += result.get("duration", 0)

            formats = self.config.get("output", {}).get("formats", ["json", "srt", "txt"])
            output_base = self._output_base(file_path)
            save_all_formats(result, str(output_base), formats)
            self._mark_processed(file_path, result)
            
            # v2: Mark job complete in database
            self.job_manager.complete_job(
                job_id,
                result=result,
                output_dir=str(output_base.parent),
                output_formats=formats,
            )

            # Clear failure history on success.
            self._failure_counts.pop(key, None)
            self._next_retry_at.pop(key, None)

            logger.info("Complete: %s (job %s)", file_path.name, job_id[:8])
            return True

        except Exception as exc:
            logger.error("Failed to process %s: %s", file_path, exc, exc_info=True)

            with metrics_lock:
                metrics["files_failed_total"] += 1

            # v2: Mark job failed in database (handles retry logic)
            will_retry = self.job_manager.fail_job(job_id, str(exc), retry=True)
            
            if not will_retry:
                # Permanent failure - also track locally
                self.processed_files.add(key)
            
            # Keep local back-off logic for when database is unavailable
            count = self._failure_counts.get(key, 0) + 1
            self._failure_counts[key] = count
            if count >= _MAX_FAILURES:
                logger.error(
                    "Permanently skipping %s after %d failures", file_path.name, count
                )
                self.processed_files.add(key)  # Treat as done to stop retrying.
            else:
                delay = _BACKOFF_BASE * (2 ** (count - 1))
                logger.warning(
                    "Will retry %s in %ds (attempt %d/%d)",
                    file_path.name, delay, count, _MAX_FAILURES,
                )
                self._next_retry_at[key] = time.monotonic() + delay

            return False

        finally:
            # Clean up temp audio file if we created one
            if audio_is_temp and audio_path and audio_path.exists():
                try:
                    audio_path.unlink()
                    logger.debug("Cleaned up temp audio: %s", audio_path)
                except OSError as exc:
                    logger.warning("Failed to clean up temp audio %s: %s", audio_path, exc)
            
            with self._in_flight_lock:
                self._in_flight.discard(key)
            self.current_file = None
            self.current_job_id = None
            self.current_start_time = None
            update_state(
                upload_bytes_sent=0, upload_bytes_total=0,
                whisper_state=None, whisper_stage=None,
            )
            self._update_dashboard()

    # ------------------------------------------------------------------
    # Scan & run
    # ------------------------------------------------------------------

    def _scan_directories(self) -> list[Path]:
        """Return eligible files sorted by modification time (oldest first)."""
        new_files: list[Path] = []
        for d in (self.config.get("watch", {}).get("directories") or []):
            dp = Path(d)
            if not dp.exists():
                logger.warning("Watch directory not found: %s", dp)
                continue
            for ext in self.config.get("watch", {}).get("extensions", []):
                for fp in dp.rglob(f"*{ext}"):
                    if self._should_process(fp):
                        new_files.append(fp)
        new_files.sort(key=lambda p: p.stat().st_mtime)
        return new_files

    def _pre_filter_stable(self, files: list[Path]) -> list[Path]:
        """
        Run stability checks concurrently and return only stable files.
        This sleeps briefly (stable_seconds) but does so once before the
        processing queue is entered, avoiding C5's loop-blocking pattern.
        """
        stable: list[Path] = []
        threads: list[threading.Thread] = []
        results: dict[str, bool] = {}

        def check(fp: Path) -> None:
            results[str(fp)] = self._is_file_stable(fp)

        for fp in files:
            t = threading.Thread(target=check, args=(fp,), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()

        for fp in files:
            if results.get(str(fp), False):
                stable.append(fp)
            else:
                logger.warning("File not stable, deferring: %s", fp)

        return stable

    def run_once(self) -> None:
        self._update_dashboard()

        if not self.client.is_available():
            logger.warning("Whisper server not available, skipping cycle")
            if not self.client.wait_for_server(max_wait=60):
                logger.error("Server still unavailable after 60s")
                return

        candidates = self._scan_directories()
        if not candidates:
            logger.debug("No new files found")
            return

        logger.info("Found %d candidate file(s)", len(candidates))
        stable = self._pre_filter_stable(candidates)

        if stable:
            with metrics_lock:
                metrics["files_discovered_total"] += len(stable)

        for fp in stable:
            self.process_file(fp)

    def run(self) -> None:
        poll = self.config.get("processing", {}).get("poll_interval", 30)
        logger.info(
            "Starting orchestrator — dirs=%s server=%s poll=%ds",
            self.config.get("watch", {}).get("directories") or [],
            self.config.get("whisper_server", {}).get("url"),
            poll,
        )
        while True:
            try:
                self.run_once()
            except KeyboardInterrupt:
                logger.info("Shutting down")
                break
            except Exception as exc:
                logger.error("Error in main loop: %s", exc, exc_info=True)
            time.sleep(poll)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    config_path = os.environ.get(
        "ORCHESTRATOR_CONFIG",
        "/etc/transcription-orchestrator/config.yaml",
    )
    if len(sys.argv) > 1:
        config_path = sys.argv[1]

    with open(config_path) as f:
        config = yaml.safe_load(f)

    _setup_logging(config)

    # Create orchestrator first so dashboard can reference it
    orchestrator = TranscriptionOrchestrator(config_path)
    
    # Set orchestrator reference for dashboard API endpoints
    set_orchestrator(orchestrator)
    
    dashboard_cfg = config.get("dashboard", {})
    if dashboard_cfg.get("enabled", True):
        port = dashboard_cfg.get("port", 8080)
        logger.info("Starting dashboard on port %d", port)
        threading.Thread(
            target=run_dashboard, kwargs={"host": "0.0.0.0", "port": port}, daemon=True
        ).start()

    orchestrator.run()


if __name__ == "__main__":
    main()
