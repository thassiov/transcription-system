#!/usr/bin/env python3
"""
Transcription Orchestrator
Watches directories for new media files and sends them for transcription
Now with dashboard integration!
"""

import os
import sys
import time
import re
import logging
import threading
from pathlib import Path
from typing import Set, Optional
from datetime import datetime
import yaml

from client import WhisperClient
from formatter import save_all_formats
from dashboard import run_dashboard, update_state, scan_directory_status, metrics, metrics_lock

# Setup logging
def setup_logging(config: dict):
    log_config = config.get("logging", {})
    log_level = getattr(logging, log_config.get("level", "INFO"))
    log_file = log_config.get("file")
    
    handlers = [logging.StreamHandler()]
    
    if log_file:
        log_dir = Path(log_file).parent
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file))
    
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=handlers
    )

logger = logging.getLogger(__name__)


class TranscriptionOrchestrator:
    """Watches for new files and orchestrates transcription"""
    
    def __init__(self, config_path: str):
        self.config = self._load_config(config_path)
        self.client = self._create_client()
        self.processed_files: Set[str] = set()
        self._load_processed_files()
        
        # Dashboard state
        self.current_file = None
        self.current_start_time = None
    
    def _load_config(self, config_path: str) -> dict:
        """Load configuration from YAML file"""
        config_path = Path(config_path)
        
        if not config_path.exists():
            raise FileNotFoundError(f"Config not found: {config_path}")
        
        with open(config_path) as f:
            config = yaml.safe_load(f)
        
        logger.info(f"Loaded config from {config_path}")
        return config
    
    def _create_client(self) -> WhisperClient:
        """Create Whisper client from config"""
        server_config = self.config.get("whisper_server", {})
        
        return WhisperClient(
            server_url=server_config.get("url", "http://localhost:9000"),
            timeout=server_config.get("timeout", 3600),
            retry_attempts=server_config.get("retry_attempts", 3),
            retry_delay=server_config.get("retry_delay", 30)
        )
    
    def _get_marker_path(self, file_path: Path) -> Path:
        """Get path for marker file"""
        marker_ext = self.config.get("processing", {}).get("marker_extension", ".transcribed")
        return file_path.with_suffix(file_path.suffix + marker_ext)
    
    def _load_processed_files(self):
        """Load list of already processed files from markers"""
        watch_dirs = self.config.get("watch", {}).get("directories", [])
        
        for dir_path in watch_dirs:
            dir_path = Path(dir_path)
            if not dir_path.exists():
                continue
            
            marker_ext = self.config.get("processing", {}).get("marker_extension", ".transcribed")
            
            for marker in dir_path.rglob(f"*{marker_ext}"):
                original = marker.with_suffix("")
                if original.suffix:  # Has an extension
                    self.processed_files.add(str(original))
        
        logger.info(f"Found {len(self.processed_files)} previously processed files")
    
    def _is_file_stable(self, file_path: Path) -> bool:
        """Check if file is stable (not being written)"""
        stable_seconds = self.config.get("processing", {}).get("stable_seconds", 10)
        
        try:
            size1 = file_path.stat().st_size
            mtime1 = file_path.stat().st_mtime
            
            time.sleep(stable_seconds)
            
            size2 = file_path.stat().st_size
            mtime2 = file_path.stat().st_mtime
            
            return size1 == size2 and mtime1 == mtime2
        except OSError:
            return False
    
    def _should_process(self, file_path: Path) -> bool:
        """Check if file should be processed"""
        # Check extension
        extensions = self.config.get("watch", {}).get("extensions", [])
        if file_path.suffix.lower() not in extensions:
            return False
        
        # Check ignore patterns
        ignore_patterns = self.config.get("watch", {}).get("ignore", [])
        for pattern in ignore_patterns:
            if re.match(pattern, file_path.name):
                logger.debug(f"Ignoring {file_path.name} (matches {pattern})")
                return False
        
        # Check if already processed
        skip_existing = self.config.get("processing", {}).get("skip_existing", True)
        if skip_existing:
            marker_path = self._get_marker_path(file_path)
            if marker_path.exists():
                return False
            if str(file_path) in self.processed_files:
                return False
        
        return True
    
    def _get_output_base_path(self, source_path: Path) -> Path:
        """Get base path for output files"""
        output_config = self.config.get("output", {})
        mode = output_config.get("mode", "same_folder")
        
        if mode == "custom_folder":
            custom_folder = Path(output_config.get("custom_folder", "/tmp/transcriptions"))
            custom_folder.mkdir(parents=True, exist_ok=True)
            return custom_folder / source_path.stem
        else:
            # Same folder as source
            return source_path.with_suffix("")
    
    def _mark_processed(self, file_path: Path, result: dict):
        """Mark file as processed"""
        marker_path = self._get_marker_path(file_path)
        
        # Write marker with metadata
        marker_data = {
            "processed_at": datetime.now().isoformat(),
            "duration": result.get("duration"),
            "language": result.get("language"),
            "speakers": result.get("speakers", []),
            "processing_time": result.get("processing_time")
        }
        
        marker_path.write_text(yaml.dump(marker_data), encoding="utf-8")
        self.processed_files.add(str(file_path))
    
    def _estimate_file_duration(self, file_path: Path) -> float:
        """Estimate audio duration from file size"""
        try:
            size_gb = file_path.stat().st_size / (1024**3)
            return size_gb * 3600  # Rough: 1GB ≈ 1 hour
        except:
            return 3600  # Default 1 hour
    
    def _update_dashboard(self):
        """Update dashboard with current state"""
        # Get directory scan
        dir_status = scan_directory_status(self.config)
        
        # Get server health
        server_status = self.client.health_check()
        
        # Calculate progress for current file
        current_progress = 0
        if self.current_file and self.current_start_time:
            elapsed = (datetime.now() - self.current_start_time).total_seconds()
            estimated_duration = self._estimate_file_duration(Path(self.current_file))
            # Rough estimate: 10 min processing per hour of audio
            estimated_processing = estimated_duration * (10 / 60)
            current_progress = min(95, int((elapsed / estimated_processing) * 100)) if estimated_processing > 0 else 0
        
        update_state(
            current_file=Path(self.current_file).name if self.current_file else None,
            current_progress=current_progress,
            current_start_time=self.current_start_time.isoformat() if self.current_start_time else None,
            current_duration=self._estimate_file_duration(Path(self.current_file)) if self.current_file else None,
            pending_files=dir_status.get("pending", []),
            pending_count=dir_status.get("pending_count", 0),
            completed_files=dir_status.get("completed", []),
            completed_count=dir_status.get("completed_count", 0),
            failed_files=[],
            server_status=server_status,
            pending=dir_status.get("pending", []),
            completed=dir_status.get("completed", [])
        )

    def process_file(self, file_path: Path) -> bool:
        """Process a single file with upload progress and status polling"""
        logger.info(f"Processing: {file_path}")

        # Update dashboard - starting
        self.current_file = str(file_path)
        self.current_start_time = datetime.now()
        file_size = file_path.stat().st_size
        self._update_dashboard()

        # Track upload progress
        def on_upload_progress(bytes_sent: int, total_bytes: int):
            update_state(
                upload_bytes_sent=bytes_sent,
                upload_bytes_total=total_bytes,
                whisper_state="uploading"
            )

        try:
            # Check if file is stable
            if not self._is_file_stable(file_path):
                logger.warning(f"File not stable, skipping: {file_path}")
                return False

            # Get transcription options
            trans_config = self.config.get("transcription", {})
            diarize = trans_config.get("diarize", True)
            language = trans_config.get("language")
            if language == "auto":
                language = None

            # Update metrics - file sent
            with metrics_lock:
                metrics["files_sent_total"] += 1
                metrics["bytes_sent_total"] += file_size

            # Send for transcription with progress tracking
            # Note: The request blocks until complete, but whisper /status is pollable
            result = self.client.transcribe(
                str(file_path),
                diarize=diarize,
                language=language,
                progress_callback=on_upload_progress
            )

            if not result.get("success"):
                logger.error(f"Transcription failed: {result.get('error')}")
                with metrics_lock:
                    metrics["files_failed_total"] += 1
                return False

            # Update metrics - success
            with metrics_lock:
                metrics["files_completed_total"] += 1
                metrics["audio_seconds_total"] += result.get("duration", 0)

            # Save outputs
            output_base = self._get_output_base_path(file_path)
            formats = self.config.get("output", {}).get("formats", ["json", "srt", "txt"])

            saved = save_all_formats(result, str(output_base), formats)

            # Mark as processed
            self._mark_processed(file_path, result)

            logger.info(f"Complete: {file_path.name} -> {len(saved)} output files")
            return True

        except Exception as e:
            logger.error(f"Failed to process {file_path}: {e}", exc_info=True)
            with metrics_lock:
                metrics["files_failed_total"] += 1
            return False

        finally:
            # Update dashboard - finished
            self.current_file = None
            self.current_start_time = None
            update_state(
                upload_bytes_sent=0,
                upload_bytes_total=0,
                whisper_state=None,
                whisper_stage=None
            )
            self._update_dashboard()
    
    def scan_directories(self) -> list:
        """Scan watch directories for new files"""
        new_files = []
        watch_dirs = self.config.get("watch", {}).get("directories", [])
        
        for dir_path in watch_dirs:
            dir_path = Path(dir_path)
            
            if not dir_path.exists():
                logger.warning(f"Watch directory not found: {dir_path}")
                continue
            
            # Scan for media files
            extensions = self.config.get("watch", {}).get("extensions", [])
            
            for ext in extensions:
                for file_path in dir_path.rglob(f"*{ext}"):
                    if self._should_process(file_path):
                        new_files.append(file_path)
        
        return new_files
    
    def run_once(self):
        """Run a single scan and process cycle"""
        # Update dashboard
        self._update_dashboard()

        # Check server availability
        if not self.client.is_available():
            logger.warning("Whisper server not available, waiting...")
            if not self.client.wait_for_server(max_wait=60):
                logger.error("Server not available, skipping cycle")
                return

        # Scan for new files
        new_files = self.scan_directories()

        if new_files:
            logger.info(f"Found {len(new_files)} new file(s) to process")

            # Update discovered count (only count newly discovered)
            with metrics_lock:
                metrics["files_discovered_total"] += len(new_files)

            for file_path in new_files:
                self.process_file(file_path)
        else:
            logger.debug("No new files found")
    
    def run(self):
        """Run continuous watch loop"""
        poll_interval = self.config.get("processing", {}).get("poll_interval", 30)
        
        logger.info("Starting transcription orchestrator...")
        logger.info(f"Watching: {self.config.get('watch', {}).get('directories', [])}")
        logger.info(f"Server: {self.config.get('whisper_server', {}).get('url')}")
        logger.info(f"Poll interval: {poll_interval}s")
        
        while True:
            try:
                self.run_once()
            except KeyboardInterrupt:
                logger.info("Shutting down...")
                break
            except Exception as e:
                logger.error(f"Error in main loop: {e}", exc_info=True)
            
            time.sleep(poll_interval)


def main():
    # Default config path
    config_path = os.environ.get(
        "ORCHESTRATOR_CONFIG",
        "/etc/transcription-orchestrator/config.yaml"
    )
    
    # Allow override via command line
    if len(sys.argv) > 1:
        config_path = sys.argv[1]
    
    # Load config and setup logging
    with open(config_path) as f:
        config = yaml.safe_load(f)
    
    setup_logging(config)
    
    # Start dashboard in background thread
    dashboard_config = config.get("dashboard", {})
    dashboard_enabled = dashboard_config.get("enabled", True)
    dashboard_port = dashboard_config.get("port", 8080)
    
    if dashboard_enabled:
        logger.info(f"Starting dashboard on port {dashboard_port}...")
        dashboard_thread = threading.Thread(
            target=run_dashboard,
            kwargs={"host": "0.0.0.0", "port": dashboard_port},
            daemon=True
        )
        dashboard_thread.start()
        logger.info(f"Dashboard available at http://0.0.0.0:{dashboard_port}")
    
    # Run orchestrator
    orchestrator = TranscriptionOrchestrator(config_path)
    orchestrator.run()


if __name__ == "__main__":
    main()
