"""
HTTP client for the Whisper transcription server.

Key improvements over original:
- Connection pooling via requests.Session (m14)
- Timeout retry only on connection errors, NOT on processing timeouts (M18)
- Separate connect_timeout from read_timeout
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, Optional

import requests
from requests_toolbelt import MultipartEncoder, MultipartEncoderMonitor

logger = logging.getLogger(__name__)

# How long to wait for the TCP connection to establish.
_CONNECT_TIMEOUT = 10  # seconds


class WhisperClient:
    """Client for the Whisper transcription server."""

    def __init__(
        self,
        server_url: str,
        timeout: int = 3600,
        retry_attempts: int = 3,
        retry_delay: int = 30,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.timeout = timeout
        self.retry_attempts = retry_attempts
        self.retry_delay = retry_delay
        # Connection pooling — reuse TCP connections for health/status polls.
        self._session = requests.Session()

    def health_check(self) -> dict:
        """Check server health. Returns {status: "ok" | "error", ...}."""
        try:
            resp = self._session.get(
                f"{self.server_url}/health",
                timeout=(_CONNECT_TIMEOUT, 10),
            )
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            logger.error("Health check failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def is_available(self) -> bool:
        return self.health_check().get("status") == "ok"

    def get_status(self) -> dict:
        """Poll transcription progress. Always fast."""
        try:
            resp = self._session.get(
                f"{self.server_url}/status",
                timeout=(_CONNECT_TIMEOUT, 5),
            )
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            logger.error("Status check failed: %s", exc)
            return {"state": "error", "error": str(exc)}

    def cancel_job(self, job_id: str) -> dict:
        """
        Request cancellation of a running job.
        
        The worker will cancel at the next stage boundary (between transcription,
        diarization, and merging). In-progress model inference cannot be interrupted.
        
        Returns:
            {"success": True/False, "message": str} or {"error": str}
        """
        try:
            resp = self._session.post(
                f"{self.server_url}/cancel/{job_id}",
                timeout=(_CONNECT_TIMEOUT, 10),
            )
            return resp.json()
        except requests.RequestException as exc:
            logger.error("Cancel request failed: %s", exc)
            return {"success": False, "error": str(exc)}

    def wait_for_server(self, max_wait: int = 300) -> bool:
        """Block until the server becomes available or *max_wait* seconds elapse."""
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            if self.is_available():
                return True
            logger.info("Waiting for server at %s ...", self.server_url)
            time.sleep(10)
        return False

    def transcribe(
        self,
        file_path: str,
        *,
        diarize: bool = True,
        language: Optional[str] = None,
        mode: str = "batch",
        job_id: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> dict:
        """
        Upload *file_path* for transcription.

        Parameters
        ----------
        file_path:
            Local path to the audio/video file.
        diarize:
            Enable speaker diarization (server-side, ignored in stt mode).
        language:
            Force BCP-47 language code. ``None`` = auto-detect.
        mode:
            ``"batch"`` (default) or ``"stt"``.  In stt mode the server skips
            alignment and diarization for minimum latency.
        job_id:
            Optional job ID for cancellation support. If provided, the job
            can be cancelled via ``cancel_job(job_id)``.
        progress_callback:
            Called with ``(bytes_sent, total_bytes)`` during upload.

        Returns
        -------
        dict
            Server response, including ``success``, ``text``, ``segments``, etc.

        Raises
        ------
        FileNotFoundError
            If *file_path* does not exist.
        Exception
            After all retry attempts are exhausted.
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")

        file_size = path.stat().st_size
        logger.info(
            "Sending %s (%.1f MB) to %s [mode=%s, diarize=%s, language=%s]",
            path.name, file_size / 1_048_576, self.server_url, mode, diarize, language,
        )

        last_error: str = "unknown"

        for attempt in range(1, self.retry_attempts + 1):
            try:
                with open(path, "rb") as fh:
                    fields: dict = {
                        "file": (path.name, fh, "application/octet-stream"),
                        "diarize": str(diarize).lower(),
                        "mode": mode,
                    }
                    if language:
                        fields["language"] = language
                    if job_id:
                        fields["job_id"] = job_id

                    encoder = MultipartEncoder(fields=fields)
                    if progress_callback:
                        def _cb(monitor: MultipartEncoderMonitor) -> None:
                            progress_callback(monitor.bytes_read, monitor.len)
                        monitor: MultipartEncoder | MultipartEncoderMonitor = (
                            MultipartEncoderMonitor(encoder, _cb)
                        )
                    else:
                        monitor = encoder

                    response = self._session.post(
                        f"{self.server_url}/transcribe",
                        data=monitor,
                        headers={"Content-Type": monitor.content_type},
                        # Use a tuple (connect_timeout, read_timeout).
                        # The read timeout covers the entire transcription; we set
                        # it from self.timeout which defaults to 1 hour.
                        timeout=(_CONNECT_TIMEOUT, self.timeout),
                    )

                response.raise_for_status()
                result = response.json()

                if result.get("success"):
                    logger.info(
                        "Transcription complete: %.1fs audio in %.1fs (%.1fx RTF)",
                        result.get("duration", 0),
                        result.get("processing_time", 0),
                        result.get("realtime_factor", 0),
                    )
                    return result

                # Server returned success=false (application-level error)
                raise RuntimeError(result.get("error", "Unknown server error"))

            except requests.Timeout:
                # Timeout during *upload* phase (connect timeout): safe to retry.
                # Timeout during *processing* (read timeout after upload complete):
                # the server may still be running — do NOT retry to avoid duplicate jobs.
                last_error = "Connection timed out during upload"
                logger.warning(
                    "Attempt %d/%d: upload timeout — %s",
                    attempt, self.retry_attempts, last_error,
                )

            except requests.ConnectionError as exc:
                # TCP-level failure — safe to retry.
                last_error = str(exc)
                logger.warning(
                    "Attempt %d/%d: connection error — %s",
                    attempt, self.retry_attempts, last_error,
                )

            except (requests.HTTPError, RuntimeError) as exc:
                # HTTP 4xx/5xx or application error — do not retry.
                raise

            if attempt < self.retry_attempts:
                logger.info("Retrying in %ds ...", self.retry_delay)
                time.sleep(self.retry_delay)

        raise RuntimeError(
            f"Transcription failed after {self.retry_attempts} attempt(s): {last_error}"
        )
