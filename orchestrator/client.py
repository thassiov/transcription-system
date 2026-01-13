"""
Client for communicating with the Whisper transcription server
"""

import requests
import logging
from pathlib import Path
from typing import Optional, Callable
import time

from requests_toolbelt import MultipartEncoder, MultipartEncoderMonitor

logger = logging.getLogger(__name__)


class WhisperClient:
    """Client for the Whisper transcription server"""
    
    def __init__(
        self,
        server_url: str,
        timeout: int = 3600,
        retry_attempts: int = 3,
        retry_delay: int = 30
    ):
        self.server_url = server_url.rstrip('/')
        self.timeout = timeout
        self.retry_attempts = retry_attempts
        self.retry_delay = retry_delay
    
    def health_check(self) -> dict:
        """Check if server is healthy and get system info"""
        try:
            response = requests.get(
                f"{self.server_url}/health",
                timeout=10
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Health check failed: {e}")
            return {"status": "error", "error": str(e)}
    
    def is_available(self) -> bool:
        """Check if server is available"""
        health = self.health_check()
        return health.get("status") == "ok"

    def get_status(self) -> dict:
        """Get detailed whisper server status"""
        try:
            response = requests.get(
                f"{self.server_url}/status",
                timeout=5
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Status check failed: {e}")
            return {"state": "error", "error": str(e)}

    def wait_for_server(self, max_wait: int = 300) -> bool:
        """Wait for server to become available"""
        start_time = time.time()
        
        while time.time() - start_time < max_wait:
            if self.is_available():
                return True
            logger.info(f"Waiting for server at {self.server_url}...")
            time.sleep(10)
        
        return False
    
    def transcribe(
        self,
        file_path: str,
        diarize: bool = True,
        language: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None
    ) -> dict:
        """
        Send file to server for transcription with upload progress tracking

        Args:
            file_path: Path to audio/video file
            diarize: Enable speaker diarization
            language: Force language (None for auto)
            progress_callback: Called with (bytes_sent, total_bytes) during upload

        Returns:
            Transcription result dict
        """
        file_path = Path(file_path)

        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        file_size = file_path.stat().st_size
        file_size_mb = file_size / (1024 * 1024)
        logger.info(f"Sending {file_path.name} ({file_size_mb:.1f} MB) to server...")

        # Send with retries
        last_error = None
        for attempt in range(1, self.retry_attempts + 1):
            try:
                # Create multipart encoder for streaming upload
                with open(file_path, 'rb') as f:
                    fields = {
                        'file': (file_path.name, f, 'application/octet-stream'),
                        'diarize': str(diarize).lower(),
                    }
                    if language:
                        fields['language'] = language

                    encoder = MultipartEncoder(fields=fields)

                    # Wrap with monitor for progress callback
                    if progress_callback:
                        def callback(monitor):
                            progress_callback(monitor.bytes_read, monitor.len)
                        monitor = MultipartEncoderMonitor(encoder, callback)
                    else:
                        monitor = encoder

                    response = requests.post(
                        f"{self.server_url}/transcribe",
                        data=monitor,
                        headers={'Content-Type': monitor.content_type},
                        timeout=self.timeout
                    )

                response.raise_for_status()
                result = response.json()

                if result.get("success"):
                    logger.info(
                        f"Transcription complete: {result.get('duration', 0):.1f}s audio "
                        f"in {result.get('processing_time', 0):.1f}s "
                        f"({result.get('realtime_factor', 0):.1f}x realtime)"
                    )
                    return result
                else:
                    raise Exception(result.get("error", "Unknown error"))

            except requests.Timeout:
                last_error = "Request timed out"
                logger.warning(f"Attempt {attempt}/{self.retry_attempts}: Timeout")

            except requests.RequestException as e:
                last_error = str(e)
                logger.warning(f"Attempt {attempt}/{self.retry_attempts}: {e}")

            if attempt < self.retry_attempts:
                logger.info(f"Retrying in {self.retry_delay}s...")
                time.sleep(self.retry_delay)

        raise Exception(f"Transcription failed after {self.retry_attempts} attempts: {last_error}")
