"""Transcription job processing logic."""

import shutil
import time
from pathlib import Path
from typing import Any

from worker.broker_client import BrokerClient, BrokerClientError
from worker.formatters import generate_srt, generate_txt, generate_vtt
from worker.log import get_logger
from worker.progress import ProgressReporter
from worker.speaches_client import (
    SpeachesClient,
    SpeachesError,
    merge_transcript_with_speakers,
)

logger = get_logger(__name__)


class TranscriptionError(Exception):
    """Error during transcription processing."""


async def process_job(
    job_id: str,
    file_id: str,
    options: dict[str, Any],
    broker: BrokerClient,
    speaches: SpeachesClient,
    progress: ProgressReporter,
    temp_dir: Path,
) -> dict[str, Any]:
    """Process a transcription job.

    1. Download source audio from broker
    2. Transcribe with Speaches
    3. Diarize if requested
    4. Generate output formats
    5. Upload results to broker

    Args:
        job_id: Job ID from PGQueuer
        file_id: File ID in broker storage
        options: Processing options (language, diarize, output_formats)
        broker: Broker client instance
        speaches: Speaches client instance
        progress: Progress reporter instance
        temp_dir: Temporary directory for this job

    Returns:
        Final transcription result

    Raises:
        TranscriptionError: If processing fails
    """
    log = logger.bind(job_id=job_id, file_id=file_id)
    start_time = time.time()

    # Extract options with defaults
    language = options.get("language", "auto")
    diarize = options.get("diarize", True)
    output_formats = options.get("output_formats", ["json", "srt", "txt"])

    log.info("Processing job", language=language, diarize=diarize)

    # Create temp directory
    job_temp = temp_dir / job_id
    job_temp.mkdir(parents=True, exist_ok=True)
    audio_path = job_temp / "source.wav"

    try:
        # 1. Download source audio
        await progress.downloading(0)
        try:
            await broker.download_source(file_id, audio_path)
        except BrokerClientError as e:
            raise TranscriptionError(f"Failed to download source: {e}") from e
        await progress.downloading(100)

        # 2. Transcribe with Speaches (streaming for progress updates)
        await progress.transcribing(0)

        async def on_transcription_progress(
            segment_index: int, total_segments: int, segment_end: float  # noqa: ARG001
        ) -> None:
            """Handle streaming segment events from Speaches."""
            if total_segments > 0:
                # Progress based on segments processed
                # Final segment will be 100% when transcript.done is received
                percent = int((segment_index / total_segments) * 100)
                await progress.transcribing(
                    percent,
                    f"Transcribing: segment {segment_index}/{total_segments}",
                )

        try:
            transcript = await speaches.transcribe_streaming(
                audio_path,
                language=language if language != "auto" else None,
                progress_callback=on_transcription_progress,
            )
        except SpeachesError as e:
            raise TranscriptionError(f"Transcription failed: {e}") from e
        await progress.transcribing(100)

        # 3. Diarize if requested
        if diarize:

            async def on_diarization_progress(phase: str, status: str, percent: int) -> None:
                """Report diarization phase progress."""
                phase_names = {
                    "segmentation": "Analyzing speech patterns",
                    "embedding": "Extracting speaker features",
                    "clustering": "Identifying speakers",
                    "reconstruction": "Building speaker timeline",
                }
                message = phase_names.get(phase, f"Diarizing: {phase}")
                if status == "complete":
                    message = f"{message} (done)"
                await progress.diarizing(percent, message)

            try:
                speaker_segments = await speaches.diarize(
                    audio_path,
                    progress_callback=on_diarization_progress,
                )
                transcript = merge_transcript_with_speakers(transcript, speaker_segments)
            except SpeachesError as e:
                # Diarization failure is non-fatal - continue without speakers
                log.warning("Diarization failed, continuing without speakers", error=str(e))
                transcript["speakers"] = []
            await progress.diarizing(100, "Speaker identification complete")

        # 4. Generate output formats
        outputs: dict[str, str | None] = {
            "srt": None,
            "txt": None,
            "vtt": None,
        }

        if "srt" in output_formats:
            outputs["srt"] = generate_srt(transcript)

        if "txt" in output_formats:
            outputs["txt"] = generate_txt(transcript)

        if "vtt" in output_formats:
            outputs["vtt"] = generate_vtt(transcript)

        # 5. Upload results to broker
        await progress.uploading(0)
        try:
            await broker.upload_result(
                file_id=file_id,
                result=transcript,
                srt=outputs.get("srt"),
                txt=outputs.get("txt"),
                vtt=outputs.get("vtt"),
            )
        except BrokerClientError as e:
            raise TranscriptionError(f"Failed to upload results: {e}") from e
        await progress.uploading(100)

        # Calculate stats
        processing_time = time.time() - start_time
        duration = transcript.get("duration", 0)
        word_count = len(transcript.get("words", []))

        transcript["processing_time"] = round(processing_time, 2)
        transcript["word_count"] = word_count
        transcript["realtime_factor"] = round(
            duration / processing_time if processing_time > 0 else 0, 2
        )

        await progress.complete()

        log.info(
            "Job complete",
            processing_time=processing_time,
            duration=duration,
            word_count=word_count,
            speakers=len(transcript.get("speakers", [])),
        )

        return transcript

    except TranscriptionError:
        raise

    except Exception as e:
        log.exception("Unexpected error during processing")
        raise TranscriptionError(f"Processing failed: {e}") from e

    finally:
        # Cleanup temp files
        shutil.rmtree(job_temp, ignore_errors=True)
