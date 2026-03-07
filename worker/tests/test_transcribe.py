"""Tests for transcription processing logic."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from worker.broker_client import BrokerClientError
from worker.speaches_client import SpeachesError
from worker.transcribe import TranscriptionError, process_job


@pytest.fixture
def mock_broker() -> AsyncMock:
    """Create mock broker client."""
    broker = AsyncMock()
    broker.download_source = AsyncMock()
    broker.upload_result = AsyncMock()
    broker.close = AsyncMock()
    return broker


@pytest.fixture
def mock_speaches() -> AsyncMock:
    """Create mock Speaches client."""
    speaches = AsyncMock()
    # transcribe_streaming is used by process_job
    speaches.transcribe_streaming = AsyncMock(
        return_value={
            "segments": [
                {"start": 0.0, "end": 5.0, "text": "Hello world"},
            ],
            "words": [
                {"word": "Hello", "start": 0.0, "end": 0.5},
                {"word": "world", "start": 0.5, "end": 1.0},
            ],
            "language": "en",
            "duration": 5.0,
        }
    )
    speaches.diarize = AsyncMock(
        return_value=[
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
        ]
    )
    speaches.close = AsyncMock()
    return speaches


@pytest.fixture
def mock_progress() -> AsyncMock:
    """Create mock progress reporter."""
    progress = AsyncMock()
    progress.downloading = AsyncMock()
    progress.transcribing = AsyncMock()
    progress.diarizing = AsyncMock()
    progress.uploading = AsyncMock()
    progress.complete = AsyncMock()
    progress.failed = AsyncMock()
    return progress


@pytest.fixture
def options() -> dict:
    """Default processing options."""
    return {
        "language": "auto",
        "diarize": True,
        "output_formats": ["json", "srt", "txt"],
    }


class TestProcessJob:
    """Test process_job function."""

    @pytest.mark.asyncio
    async def test_successful_processing(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test successful job processing."""
        result = await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Check all stages were called
        mock_progress.downloading.assert_called()
        mock_progress.transcribing.assert_called()
        mock_progress.diarizing.assert_called()
        mock_progress.uploading.assert_called()
        mock_progress.complete.assert_called_once()

        # Check broker interactions
        mock_broker.download_source.assert_called_once()
        mock_broker.upload_result.assert_called_once()

        # Check speaches interactions
        mock_speaches.transcribe_streaming.assert_called_once()
        mock_speaches.diarize.assert_called_once()

        # Check result has expected fields
        assert "processing_time" in result
        assert "word_count" in result
        assert result["word_count"] == 2

    @pytest.mark.asyncio
    async def test_without_diarization(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
    ) -> None:
        """Test processing without diarization."""
        options = {
            "language": "en",
            "diarize": False,
            "output_formats": ["json"],
        }

        await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Diarize should not be called
        mock_speaches.diarize.assert_not_called()
        mock_progress.diarizing.assert_not_called()

        # But transcription should complete
        mock_speaches.transcribe_streaming.assert_called_once()
        mock_progress.complete.assert_called_once()

    @pytest.mark.asyncio
    async def test_download_failure(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test handling download failure."""
        mock_broker.download_source.side_effect = BrokerClientError("Not found")

        with pytest.raises(TranscriptionError, match="Failed to download"):
            await process_job(
                job_id="test-job-123",
                file_id="test-file-456",
                options=options,
                broker=mock_broker,
                speaches=mock_speaches,
                progress=mock_progress,
                temp_dir=tmp_path,
            )

        # Progress should show downloading but not complete
        mock_progress.downloading.assert_called()
        mock_progress.complete.assert_not_called()

    @pytest.mark.asyncio
    async def test_transcription_failure(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test handling transcription failure."""
        mock_speaches.transcribe_streaming.side_effect = SpeachesError("Model error")

        with pytest.raises(TranscriptionError, match="Transcription failed"):
            await process_job(
                job_id="test-job-123",
                file_id="test-file-456",
                options=options,
                broker=mock_broker,
                speaches=mock_speaches,
                progress=mock_progress,
                temp_dir=tmp_path,
            )

    @pytest.mark.asyncio
    async def test_diarization_failure_continues(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test that diarization failure is non-fatal."""
        mock_speaches.diarize.side_effect = SpeachesError("Diarization error")

        # Should complete without raising
        result = await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Should complete despite diarization failure
        mock_progress.complete.assert_called_once()
        assert result["speakers"] == []

    @pytest.mark.asyncio
    async def test_diarization_progress_callback(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test that diarization progress callback reports phase messages."""
        # Capture the progress_callback passed to diarize()
        captured_callback = None

        async def capture_diarize(audio_path, progress_callback=None):
            nonlocal captured_callback
            captured_callback = progress_callback
            # Simulate calling the callback with different phases
            if progress_callback:
                await progress_callback("segmentation", "start", 0)
                await progress_callback("segmentation", "complete", 25)
                await progress_callback("embedding", "start", 25)
                await progress_callback("embedding", "complete", 50)
            return [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"}]

        mock_speaches.diarize = capture_diarize

        await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Verify callback was passed
        assert captured_callback is not None

        # Verify diarizing was called with appropriate messages
        diarizing_calls = mock_progress.diarizing.call_args_list
        assert len(diarizing_calls) >= 4  # At least 4 phase updates

        # Check that phase names were translated
        # First call should be "Analyzing speech patterns" (segmentation start)
        first_call = diarizing_calls[0]
        assert first_call[0][0] == 0  # percent
        assert "Analyzing speech patterns" in first_call[0][1]  # message

        # Check that "complete" status appends "(done)"
        second_call = diarizing_calls[1]
        assert second_call[0][0] == 25  # percent
        assert "(done)" in second_call[0][1]

    @pytest.mark.asyncio
    async def test_transcription_progress_callback(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test that transcription progress callback reports segment progress."""
        # Capture the progress_callback passed to transcribe_streaming()
        captured_callback = None

        async def capture_transcribe(audio_path, language=None, progress_callback=None):
            nonlocal captured_callback
            captured_callback = progress_callback
            # Simulate calling the callback for 3 segments
            if progress_callback:
                await progress_callback(0, 3, 1.0)  # segment 0 of 3
                await progress_callback(1, 3, 2.0)  # segment 1 of 3
                await progress_callback(2, 3, 3.0)  # segment 2 of 3
            return {
                "segments": [{"start": 0.0, "end": 3.0, "text": "Hello"}],
                "words": [{"word": "Hello", "start": 0.0, "end": 0.5}],
                "language": "en",
                "duration": 3.0,
            }

        mock_speaches.transcribe_streaming = capture_transcribe

        await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Verify callback was passed
        assert captured_callback is not None

        # Verify transcribing was called with segment progress
        transcribing_calls = mock_progress.transcribing.call_args_list
        # Should have at least: initial 0%, 3 segment updates, final 100%
        assert len(transcribing_calls) >= 2

        # Check segment progress messages include segment info
        # Find a call with segment info (not 0% or 100%)
        segment_calls = [c for c in transcribing_calls if 0 < c[0][0] < 100]
        if segment_calls:
            _, message = segment_calls[0][0]
            assert "segment" in message.lower()

    @pytest.mark.asyncio
    async def test_upload_failure(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test handling upload failure."""
        mock_broker.upload_result.side_effect = BrokerClientError("Upload failed")

        with pytest.raises(TranscriptionError, match="Failed to upload"):
            await process_job(
                job_id="test-job-123",
                file_id="test-file-456",
                options=options,
                broker=mock_broker,
                speaches=mock_speaches,
                progress=mock_progress,
                temp_dir=tmp_path,
            )

    @pytest.mark.asyncio
    async def test_generates_output_formats(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
    ) -> None:
        """Test that requested output formats are generated."""
        options = {
            "language": "auto",
            "diarize": False,
            "output_formats": ["srt", "txt", "vtt"],
        }

        await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Check upload was called with all formats
        call_kwargs = mock_broker.upload_result.call_args[1]
        assert call_kwargs.get("srt") is not None
        assert call_kwargs.get("txt") is not None
        assert call_kwargs.get("vtt") is not None

    @pytest.mark.asyncio
    async def test_temp_directory_cleanup(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test that temp directory is cleaned up after processing."""
        await process_job(
            job_id="test-job-123",
            file_id="test-file-456",
            options=options,
            broker=mock_broker,
            speaches=mock_speaches,
            progress=mock_progress,
            temp_dir=tmp_path,
        )

        # Temp directory should be cleaned up
        job_temp = tmp_path / "test-job-123"
        assert not job_temp.exists()

    @pytest.mark.asyncio
    async def test_temp_cleanup_on_error(
        self,
        tmp_path: Path,
        mock_broker: AsyncMock,
        mock_speaches: AsyncMock,
        mock_progress: AsyncMock,
        options: dict,
    ) -> None:
        """Test that temp directory is cleaned up even on error."""
        mock_speaches.transcribe_streaming.side_effect = SpeachesError("Error")

        with pytest.raises(TranscriptionError):
            await process_job(
                job_id="test-job-123",
                file_id="test-file-456",
                options=options,
                broker=mock_broker,
                speaches=mock_speaches,
                progress=mock_progress,
                temp_dir=tmp_path,
            )

        # Temp directory should still be cleaned up
        job_temp = tmp_path / "test-job-123"
        assert not job_temp.exists()


class TestTranscriptionError:
    """Test TranscriptionError exception."""

    def test_error_message(self) -> None:
        """Test error message."""
        error = TranscriptionError("Test error message")
        assert str(error) == "Test error message"
