"""HTTP client for Speaches transcription service."""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import httpx

from worker.log import get_logger

if TYPE_CHECKING:
    from pathlib import Path

logger = get_logger(__name__)

# Type aliases for progress callbacks
# For transcription: (segment_index, total_segments, segment_end_time)
ProgressCallback = Callable[[int, int, float], None | Awaitable[None]]

# For diarization: (phase_name, status, percent)
# Phase names: "segmentation", "embedding", "clustering", "reconstruction"
# Status values: "start" or "complete"
DiarizationProgressCallback = Callable[[str, str, int], None | Awaitable[None]]


class SpeachesError(Exception):
    """Error from Speaches service."""


class SpeachesClient:
    """Client for Speaches transcription and diarization.

    Uses the OpenAI-compatible API for transcription and the built-in
    ONNX diarization for speaker identification.
    """

    def __init__(
        self,
        base_url: str,
        model: str = "Systran/faster-whisper-small",
        timeout: float = 3600,
    ) -> None:
        """Initialize the Speaches client.

        Args:
            base_url: Speaches service URL
            model: Whisper model to use
            timeout: Request timeout in seconds (default 1 hour for long files)
        """
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
            )
        return self._client

    async def check_health(self) -> bool:
        """Check if Speaches is healthy.

        Returns:
            True if healthy, False otherwise
        """
        try:
            client = await self._get_client()
            response = await client.get(f"{self.base_url}/health")
            return response.status_code == 200
        except Exception:
            return False

    async def get_init_status(self) -> dict[str, Any]:
        """Get Speaches initialization status.

        Queries the /v1/downloads/status endpoint to check if models are
        being downloaded. This endpoint is added by the download-status patch.

        Returns:
            Status dict with keys:
            - status: "initializing" | "ready" | "unavailable" | "error"
            - message: Human-readable status message
            - download: Download progress (if downloading), includes:
                - is_downloading: bool
                - current_model: model ID being downloaded
                - progress: {percent, files_done, files_total, bytes_done, bytes_total, speed_bps, eta_seconds}
        """
        try:
            client = await self._get_client()

            # First check if server is up
            health_response = await client.get(
                f"{self.base_url}/health",
                timeout=httpx.Timeout(5.0),
            )

            if health_response.status_code != 200:
                return {"status": "unavailable", "message": "Health check failed"}

            # Check download status
            download_response = await client.get(
                f"{self.base_url}/v1/downloads/status",
                timeout=httpx.Timeout(5.0),
            )

            if download_response.status_code == 200:
                download_status = download_response.json()

                if download_status.get("is_downloading"):
                    model = download_status.get("current_model", "unknown")
                    progress = download_status.get("progress", {})
                    percent = progress.get("percent", 0)
                    return {
                        "status": "initializing",
                        "message": f"Downloading {model} ({percent}%)",
                        "download": download_status,
                    }
                return {"status": "ready", "message": "Speaches is ready"}
            if download_response.status_code == 404:
                # Endpoint not available (patch not applied), assume ready if health passed
                return {"status": "ready", "message": "Speaches is healthy (no download status)"}
            return {"status": "ready", "message": "Speaches is healthy"}

        except httpx.ConnectError:
            return {"status": "unavailable", "message": "Speaches not reachable"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def transcribe(
        self,
        audio_path: Path,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Transcribe audio file.

        Args:
            audio_path: Path to audio file (WAV)
            language: Language code or None for auto-detection

        Returns:
            Transcription result with segments and words

        Raises:
            SpeachesError: If transcription fails
        """
        url = f"{self.base_url}/v1/audio/transcriptions"
        log = logger.bind(audio_path=str(audio_path))

        log.info("Starting transcription")

        try:
            client = await self._get_client()

            with audio_path.open("rb") as f:
                files = {"file": (audio_path.name, f, "audio/wav")}
                data: dict[str, str] = {
                    "model": self.model,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "word",
                }

                if language and language != "auto":
                    data["language"] = language

                response = await client.post(url, files=files, data=data)
                response.raise_for_status()

            result = response.json()

            # Normalize response format
            words = result.get("words", [])
            if not words and "segments" in result:
                # Extract words from segments
                for seg in result.get("segments", []):
                    for w in seg.get("words", []):
                        words.append(
                            {
                                "word": w.get("word", ""),
                                "start": w.get("start", 0),
                                "end": w.get("end", 0),
                            }
                        )

            log.info(
                "Transcription complete",
                duration=result.get("duration", 0),
                word_count=len(words),
            )

            return {
                "text": result.get("text", ""),
                "words": words,
                "segments": result.get("segments", []),
                "language": result.get("language", "en"),
                "duration": result.get("duration", 0),
            }

        except httpx.HTTPStatusError as e:
            raise SpeachesError(f"Transcription failed: {e.response.status_code}") from e
        except httpx.RequestError as e:
            raise SpeachesError(f"Connection error: {e}") from e

    async def transcribe_streaming(
        self,
        audio_path: Path,
        language: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Transcribe audio with streaming progress updates.

        Uses Speaches streaming endpoint with patched segment events.
        The patch emits `transcript.segment` events containing full segment data
        (id, start, end, text, words) for each processed segment, eliminating
        the need for a second sync call.

        Args:
            audio_path: Path to audio file
            language: Language code or None for auto-detection
            progress_callback: Called with (segment_index, total_segments, segment_end)
                              for each segment event

        Returns:
            Transcription result with segments and words

        Raises:
            SpeachesError: If transcription fails
        """
        url = f"{self.base_url}/v1/audio/transcriptions"
        log = logger.bind(audio_path=str(audio_path))

        log.info("Starting streaming transcription")

        # Collect segments and metadata from stream
        segments: list[dict[str, Any]] = []
        full_text = ""
        detected_language = "en"
        duration = 0.0

        try:
            client = await self._get_client()

            # Read file content for streaming request
            with audio_path.open("rb") as f:
                file_content = f.read()

            files = {"file": (audio_path.name, file_content, "audio/wav")}
            data: dict[str, str] = {
                "model": self.model,
                "response_format": "verbose_json",
                "timestamp_granularities[]": "word",
                "stream": "true",
            }

            if language and language != "auto":
                data["language"] = language

            # Use streaming request
            async with client.stream("POST", url, files=files, data=data) as response:
                response.raise_for_status()

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue

                    try:
                        event_data = json.loads(line[6:])  # Strip "data: " prefix
                        event_type = event_data.get("type", "")

                        if event_type == "transcript.segment":
                            # Full segment with timestamps and words
                            segment = event_data.get("segment", {})
                            segments.append(segment)

                            segment_idx = event_data.get("index", 0)
                            total_segments = event_data.get("total", 0)
                            segment_end = segment.get("end", 0.0)

                            if progress_callback and total_segments > 0:
                                # Support both sync and async callbacks
                                result = progress_callback(segment_idx, total_segments, segment_end)
                                if result is not None:
                                    await result

                            log.debug(
                                "Transcription segment",
                                segment_index=segment_idx,
                                total_segments=total_segments,
                                segment_end=segment_end,
                                text=segment.get("text", "")[:50],
                            )

                        elif event_type == "transcript.done":
                            # Final metadata
                            full_text = event_data.get("text", "")
                            detected_language = event_data.get("language", "en")
                            duration = event_data.get("duration", 0.0)
                            log.info(
                                "Streaming transcription complete",
                                language=detected_language,
                                duration=duration,
                            )

                    except json.JSONDecodeError:
                        log.warning("Failed to parse SSE event", line=line)

            # Build final transcript from collected segments
            words: list[dict[str, Any]] = []
            for seg in segments:
                words.extend(seg.get("words", []))

            log.info(
                "Transcription complete",
                duration=duration,
                segment_count=len(segments),
                word_count=len(words),
            )

            return {
                "text": full_text,
                "segments": segments,
                "words": words,
                "language": detected_language,
                "duration": duration,
            }

        except httpx.HTTPStatusError as e:
            raise SpeachesError(f"Streaming transcription failed: {e.response.status_code}") from e
        except httpx.RequestError as e:
            raise SpeachesError(f"Connection error: {e}") from e

    async def diarize(
        self,
        audio_path: Path,
        progress_callback: DiarizationProgressCallback | None = None,
    ) -> list[dict[str, Any]]:
        """Run speaker diarization on audio with streaming progress.

        Args:
            audio_path: Path to audio file
            progress_callback: Called with (phase, status, percent) for each phase
                             phase: "segmentation", "embedding", "clustering", "reconstruction"
                             status: "start" or "complete"
                             percent: 0-100 overall progress

        Returns:
            List of speaker segments with start, end, and speaker fields

        Raises:
            SpeachesError: If diarization fails
        """
        url = f"{self.base_url}/v1/audio/diarization"
        log = logger.bind(audio_path=str(audio_path))

        log.info("Starting diarization")

        try:
            client = await self._get_client()

            with audio_path.open("rb") as f:
                files = {"file": (audio_path.name, f, "audio/wav")}
                # Enable streaming if we have a progress callback
                data = {
                    "response_format": "json",
                    "stream": "true" if progress_callback else "false",
                }

                if progress_callback:
                    # Streaming mode - parse SSE events
                    segments = await self._diarize_streaming(
                        client, url, files, data, progress_callback, log
                    )
                else:
                    # Non-streaming mode - simple POST
                    response = await client.post(url, files=files, data=data)
                    response.raise_for_status()
                    result = response.json()
                    segments = result.get("segments", [])

            log.info("Diarization complete", segment_count=len(segments))

            return segments

        except httpx.HTTPStatusError as e:
            raise SpeachesError(f"Diarization failed: {e.response.status_code}") from e
        except httpx.RequestError as e:
            raise SpeachesError(f"Connection error: {e}") from e

    async def _diarize_streaming(
        self,
        client: httpx.AsyncClient,
        url: str,
        files: dict[str, Any],
        data: dict[str, Any],
        progress_callback: DiarizationProgressCallback,
        log: Any,
    ) -> list[dict[str, Any]]:
        """Handle streaming diarization with SSE events."""
        segments: list[dict[str, Any]] = []

        async with client.stream("POST", url, files=files, data=data) as response:
            response.raise_for_status()

            async for raw_line in response.aiter_lines():
                line = raw_line.strip()
                if not line or not line.startswith("data: "):
                    continue

                try:
                    event_data = json.loads(line[6:])  # Skip "data: " prefix
                    event_type = event_data.get("type", "")

                    if event_type == "diarization.phase":
                        phase = event_data.get("phase", "")
                        status = event_data.get("status", "")
                        percent = event_data.get("percent", 0)

                        log.debug(
                            "Diarization phase",
                            phase=phase,
                            status=status,
                            percent=percent,
                        )

                        # Call progress callback
                        result = progress_callback(phase, status, percent)
                        if result is not None:
                            await result

                    elif event_type == "diarization.done":
                        segments = event_data.get("segments", [])
                        duration = event_data.get("duration", 0)
                        log.info(
                            "Diarization streaming complete",
                            duration=duration,
                            segment_count=len(segments),
                        )

                except json.JSONDecodeError:
                    log.warning("Failed to parse diarization SSE event", line=line)

        return segments

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None


# A word whose timestamps fall in a gap between diarization segments, or just outside the first or
# last one, still belongs to the nearest speaker if the gap is this small. The two models disagree
# about boundaries by a fraction of a second, and pauses sit between segments of one speaker.
DEFAULT_MAX_SPEAKER_GAP_SECONDS = 1.0


def _assign_speakers(
    words: list[dict[str, Any]],
    speaker_segments: list[dict[str, Any]],
    max_gap: float,
) -> None:
    """Set word["speaker"] on every word.

    A word inside one or more segments takes the speaker whose segment overlaps the word most.
    A word outside all segments takes the nearest speaker if it is within max_gap seconds, and
    UNKNOWN otherwise. Segments need not be sorted or disjoint.
    """
    ordered = sorted(
        (
            (seg["start"], seg["end"], seg["speaker"], index)
            for index, seg in enumerate(speaker_segments)
        ),
    )
    starts = [seg[0] for seg in ordered]
    longest = max((end - start for start, end, _, _ in ordered), default=0.0)

    for word in words:
        word_start = word.get("start", 0)
        word_end = word.get("end", 0)
        mid = (word_start + word_end) / 2

        # Only segments that start no later than mid + max_gap, and not before mid - max_gap - longest,
        # can be close enough.
        high = bisect_right(starts, mid + max_gap)
        low = bisect_left(starts, mid - max_gap - longest)

        best: tuple[float, float, int, str] | None = (
            None  # (distance, -overlap, original index, speaker)
        )
        for start, end, speaker, index in ordered[low:high]:
            distance = max(start - mid, 0.0, mid - end)
            if distance > max_gap:
                continue
            overlap = max(0.0, min(end, word_end) - max(start, word_start))
            candidate = (distance, -overlap, index, speaker)
            if best is None or candidate < best:
                best = candidate

        word["speaker"] = best[3] if best else "UNKNOWN"


def merge_transcript_with_speakers(
    transcript: dict[str, Any],
    speaker_segments: list[dict[str, Any]],
    max_gap: float = DEFAULT_MAX_SPEAKER_GAP_SECONDS,
) -> dict[str, Any]:
    """Merge transcription with speaker diarization.

    Assigns speaker labels to words based on timing, then groups
    consecutive words by speaker into segments.

    Args:
        transcript: Transcription result with words
        speaker_segments: Speaker segments from diarization
        max_gap: Seconds a word may lie outside every segment and still take the
            nearest speaker. 0 keeps only words inside a segment.

    Returns:
        Merged transcript with speaker labels
    """
    words = transcript.get("words", [])

    if not words or not speaker_segments:
        return transcript

    _assign_speakers(words, speaker_segments, max_gap)

    # Group words into segments by speaker
    segments: list[dict[str, Any]] = []
    current_segment: dict[str, Any] | None = None

    for word in words:
        speaker = word.get("speaker", "UNKNOWN")

        if current_segment is None or current_segment["speaker"] != speaker:
            if current_segment:
                segments.append(current_segment)

            current_segment = {
                "start": word.get("start", 0),
                "end": word.get("end", 0),
                "speaker": speaker,
                "text": word.get("word", ""),
                "words": [word],
            }
        else:
            current_segment["end"] = word.get("end", 0)
            current_segment["text"] += " " + word.get("word", "")
            current_segment["words"].append(word)

    if current_segment:
        segments.append(current_segment)

    # Clean up text
    for seg in segments:
        seg["text"] = seg["text"].strip()

    # Extract unique speakers
    speakers = list(dict.fromkeys(seg["speaker"] for seg in segments))

    return {
        "text": transcript.get("text", ""),
        "segments": segments,
        "speakers": speakers,
        "language": transcript.get("language", "en"),
        "duration": transcript.get("duration", 0),
        "words": words,
    }
