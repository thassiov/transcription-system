"""Tests for file processor service."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from broker.services.file_processor import (
    ALLOWED_EXTENSIONS,
    AUDIO_EXTENSIONS,
    TARGET_CHANNELS,
    TARGET_FORMAT,
    TARGET_SAMPLE_RATE,
    VIDEO_EXTENSIONS,
    AudioInfo,
    FileProcessingError,
    FileProcessor,
    ProcessedFile,
    get_file_processor,
)


class TestFileProcessorStatic:
    """Test FileProcessor static methods."""

    def test_is_allowed_extension_video(self) -> None:
        """Test that video extensions are allowed."""
        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is True
            assert FileProcessor.is_allowed_extension(f"test{ext.upper()}") is True

    def test_is_allowed_extension_audio(self) -> None:
        """Test that audio extensions are allowed."""
        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is True
            assert FileProcessor.is_allowed_extension(f"test{ext.upper()}") is True

    def test_is_allowed_extension_invalid(self) -> None:
        """Test that invalid extensions are rejected."""
        invalid = [".txt", ".pdf", ".doc", ".exe", ".py"]
        for ext in invalid:
            assert FileProcessor.is_allowed_extension(f"test{ext}") is False

    def test_is_video(self) -> None:
        """Test video detection."""
        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_video(f"test{ext}") is True

        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_video(f"test{ext}") is False

    def test_is_audio(self) -> None:
        """Test audio detection."""
        for ext in AUDIO_EXTENSIONS:
            assert FileProcessor.is_audio(f"test{ext}") is True

        for ext in VIDEO_EXTENSIONS:
            assert FileProcessor.is_audio(f"test{ext}") is False

    def test_allowed_extensions_complete(self) -> None:
        """Test that ALLOWED_EXTENSIONS is the union of video and audio."""
        assert ALLOWED_EXTENSIONS == VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


class TestFileProcessor:
    """Test FileProcessor class."""

    def test_init_with_defaults(self, test_settings) -> None:
        """Test initialization with default settings."""
        processor = FileProcessor()
        assert processor.settings is not None
        assert processor.storage is not None

    def test_init_with_custom_settings(self, test_settings, storage_service) -> None:
        """Test initialization with custom settings."""
        processor = FileProcessor(settings=test_settings, storage=storage_service)
        assert processor.settings == test_settings
        assert processor.storage == storage_service


class TestGetFileProcessor:
    """Test get_file_processor singleton."""

    def test_get_file_processor_returns_instance(self):
        """Test that get_file_processor returns a FileProcessor."""
        with patch("broker.services.file_processor._file_processor", None):
            processor = get_file_processor()
            assert isinstance(processor, FileProcessor)


class TestProcessMethod:
    """Test FileProcessor.process() method with mocked ffmpeg."""

    @pytest.fixture
    def mock_storage(self):
        """Create mock storage service."""
        storage = MagicMock()
        storage.compute_checksum.return_value = "abc123checksum"
        storage.save_upload = AsyncMock(return_value=Path("/tmp/test/original.wav"))
        storage.get_file_dir.return_value = Path("/tmp/test")
        storage.save_source_audio = AsyncMock()
        storage.delete_file = AsyncMock()
        return storage

    @pytest.fixture
    def mock_settings(self):
        """Create mock settings."""
        settings = MagicMock()
        settings.ffmpeg_path = "ffmpeg"
        settings.ffprobe_path = "ffprobe"
        settings.audio_format = "wav"
        settings.audio_sample_rate = 16000
        settings.audio_channels = 1
        return settings

    @pytest.fixture
    def processor(self, mock_settings, mock_storage):
        """Create FileProcessor with mocks."""
        return FileProcessor(settings=mock_settings, storage=mock_storage)

    @pytest.mark.asyncio
    async def test_process_rejects_invalid_extension(self, processor):
        """Test that process rejects files with invalid extensions."""
        file_id = uuid4()

        with pytest.raises(FileProcessingError, match="not supported"):
            await processor.process(file_id, b"content", "test.txt")

    @pytest.mark.asyncio
    async def test_process_computes_checksum(self, processor, mock_storage):
        """Test that process computes file checksum."""
        file_id = uuid4()
        content = b"test audio content"

        # Mock _extract_audio to return AudioInfo
        audio_info = AudioInfo(
            duration_seconds=10.0,
            sample_rate=16000,
            channels=1,
            format="wav",
            path=Path("/tmp/test/source.wav"),
        )

        with patch.object(processor, "_extract_audio", return_value=audio_info):
            with patch.object(Path, "write_text"):  # Mock metadata write
                await processor.process(file_id, content, "test.wav")

        mock_storage.compute_checksum.assert_called_once_with(content)

    @pytest.mark.asyncio
    async def test_process_saves_original(self, processor, mock_storage):
        """Test that process saves the original file."""
        file_id = uuid4()
        content = b"test audio content"

        audio_info = AudioInfo(
            duration_seconds=10.0,
            sample_rate=16000,
            channels=1,
            format="wav",
            path=Path("/tmp/test/source.wav"),
        )

        with patch.object(processor, "_extract_audio", return_value=audio_info):
            with patch.object(Path, "write_text"):
                await processor.process(file_id, content, "test.wav")

        mock_storage.save_upload.assert_called_once_with(file_id, content, "test.wav")

    @pytest.mark.asyncio
    async def test_process_returns_processed_file(self, processor, mock_storage):
        """Test that process returns ProcessedFile with correct data."""
        file_id = uuid4()
        content = b"test audio content"

        audio_info = AudioInfo(
            duration_seconds=15.5,
            sample_rate=16000,
            channels=1,
            format="wav",
            path=Path("/tmp/test/source.wav"),
        )

        with patch.object(processor, "_extract_audio", return_value=audio_info):
            with patch.object(Path, "write_text"):
                result = await processor.process(file_id, content, "test.wav")

        assert isinstance(result, ProcessedFile)
        assert result.file_id == file_id
        assert result.original_name == "test.wav"
        assert result.original_size == len(content)
        assert result.checksum == "abc123checksum"
        assert result.audio_info.duration_seconds == 15.5

    @pytest.mark.asyncio
    async def test_process_cleans_up_on_failure(self, processor, mock_storage):
        """Test that process cleans up storage on failure."""
        file_id = uuid4()
        content = b"test audio content"

        with patch.object(
            processor, "_extract_audio", side_effect=Exception("ffmpeg failed")
        ), pytest.raises(FileProcessingError, match="Failed to process"):
            await processor.process(file_id, content, "test.wav")

        mock_storage.delete_file.assert_called_once_with(file_id)

    @pytest.mark.asyncio
    async def test_process_writes_metadata(self, processor, mock_storage):
        """Test that process writes metadata.json."""
        file_id = uuid4()
        content = b"test audio content"

        audio_info = AudioInfo(
            duration_seconds=10.0,
            sample_rate=16000,
            channels=1,
            format="wav",
            path=Path("/tmp/test/source.wav"),
        )

        written_metadata = None

        def capture_write(data):
            nonlocal written_metadata
            written_metadata = json.loads(data)

        with patch.object(processor, "_extract_audio", return_value=audio_info):
            with patch.object(Path, "write_text", side_effect=capture_write):
                await processor.process(file_id, content, "test.wav")

        assert written_metadata is not None
        assert written_metadata["original_name"] == "test.wav"
        assert written_metadata["duration_seconds"] == 10.0
        assert written_metadata["checksum"] == "abc123checksum"


class TestExtractAudio:
    """Test _extract_audio method with mocked subprocess."""

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.ffmpeg_path = "ffmpeg"
        settings.ffprobe_path = "ffprobe"
        settings.audio_format = "wav"
        settings.audio_sample_rate = 16000
        settings.audio_channels = 1
        return settings

    @pytest.fixture
    def mock_storage(self):
        storage = MagicMock()
        storage.save_source_audio = AsyncMock()
        return storage

    @pytest.fixture
    def processor(self, mock_settings, mock_storage):
        return FileProcessor(settings=mock_settings, storage=mock_storage)

    @pytest.mark.asyncio
    async def test_extract_audio_runs_ffmpeg(self, processor):
        """Test that _extract_audio runs ffmpeg subprocess."""
        file_id = uuid4()
        source_path = Path("/tmp/source.mp4")

        # Mock successful ffmpeg process
        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(b"", b""))

        # Mock ffprobe response
        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "16000",
                "channels": 1,
                "duration": "30.5",
            }],
            "format": {"duration": "30.5"},
        })
        mock_ffprobe = AsyncMock()
        mock_ffprobe.returncode = 0
        mock_ffprobe.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec") as mock_exec:
            # First call is ffmpeg, second is ffprobe
            mock_exec.side_effect = [mock_process, mock_ffprobe]

            with patch("broker.services.file_processor.tempfile.NamedTemporaryFile"):
                with patch.object(Path, "exists", return_value=False):
                    with patch.object(Path, "unlink"):
                        audio_info = await processor._extract_audio(source_path, file_id)

        assert audio_info.duration_seconds == 30.5
        assert audio_info.sample_rate == 16000

    @pytest.mark.asyncio
    async def test_extract_audio_ffmpeg_failure(self, processor):
        """Test that _extract_audio raises on ffmpeg failure."""
        file_id = uuid4()
        source_path = Path("/tmp/source.mp4")

        mock_process = AsyncMock()
        mock_process.returncode = 1
        mock_process.communicate = AsyncMock(return_value=(b"", b"ffmpeg error"))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec", return_value=mock_process):
            with patch("broker.services.file_processor.tempfile.NamedTemporaryFile"):
                with patch.object(Path, "exists", return_value=False):
                    with patch.object(Path, "unlink"):
                        with pytest.raises(FileProcessingError, match="ffmpeg failed"):
                            await processor._extract_audio(source_path, file_id)


class TestGetAudioInfo:
    """Test _get_audio_info method."""

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.ffprobe_path = "ffprobe"
        settings.audio_format = "wav"
        settings.audio_sample_rate = 16000
        settings.audio_channels = 1
        return settings

    @pytest.fixture
    def processor(self, mock_settings):
        return FileProcessor(settings=mock_settings, storage=MagicMock())

    @pytest.mark.asyncio
    async def test_get_audio_info_parses_ffprobe(self, processor):
        """Test that _get_audio_info parses ffprobe output correctly."""
        audio_path = Path("/tmp/test.wav")

        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "44100",
                "channels": 2,
            }],
            "format": {"duration": "120.5"},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec", return_value=mock_process):
            audio_info = await processor._get_audio_info(audio_path)

        assert audio_info.duration_seconds == 120.5
        assert audio_info.sample_rate == 44100
        assert audio_info.channels == 2

    @pytest.mark.asyncio
    async def test_get_audio_info_uses_stream_duration(self, processor):
        """Test that _get_audio_info falls back to stream duration."""
        audio_path = Path("/tmp/test.wav")

        # No duration in format, only in stream
        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "16000",
                "channels": 1,
                "duration": "45.0",
            }],
            "format": {},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec", return_value=mock_process):
            audio_info = await processor._get_audio_info(audio_path)

        assert audio_info.duration_seconds == 45.0

    @pytest.mark.asyncio
    async def test_get_audio_info_no_audio_stream(self, processor):
        """Test that _get_audio_info raises when no audio stream found."""
        audio_path = Path("/tmp/test.wav")

        # Only video stream
        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "video",
            }],
            "format": {},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec", return_value=mock_process):
            with pytest.raises(FileProcessingError, match="No audio stream"):
                await processor._get_audio_info(audio_path)

    @pytest.mark.asyncio
    async def test_get_audio_info_ffprobe_failure(self, processor):
        """Test that _get_audio_info raises on ffprobe failure."""
        audio_path = Path("/tmp/test.wav")

        mock_process = AsyncMock()
        mock_process.returncode = 1
        mock_process.communicate = AsyncMock(return_value=(b"", b"ffprobe error"))

        with patch("broker.services.file_processor.asyncio.create_subprocess_exec", return_value=mock_process):
            with pytest.raises(FileProcessingError, match="ffprobe failed"):
                await processor._get_audio_info(audio_path)


class TestIsTargetFormat:
    """Test _is_target_format method."""

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.ffprobe_path = "ffprobe"
        settings.audio_format = "wav"
        settings.audio_sample_rate = 16000
        settings.audio_channels = 1
        return settings

    @pytest.fixture
    def processor(self, mock_settings):
        return FileProcessor(settings=mock_settings, storage=MagicMock())

    @pytest.mark.asyncio
    async def test_wav_16k_mono_is_target(self, processor):
        """Test that WAV 16kHz mono is recognized as target format."""
        wav_path = Path("/tmp/test.wav")

        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "16000",
                "channels": 1,
            }],
            "format": {"duration": "60.0"},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch(
            "broker.services.file_processor.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            result = await processor._is_target_format(wav_path)

        assert result is True

    @pytest.mark.asyncio
    async def test_non_wav_not_target(self, processor):
        """Test that non-WAV files are not target format."""
        mp3_path = Path("/tmp/test.mp3")

        # Should return False without calling ffprobe
        result = await processor._is_target_format(mp3_path)
        assert result is False

    @pytest.mark.asyncio
    async def test_wav_wrong_sample_rate_not_target(self, processor):
        """Test that WAV with wrong sample rate is not target format."""
        wav_path = Path("/tmp/test.wav")

        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "44100",  # Wrong sample rate
                "channels": 1,
            }],
            "format": {"duration": "60.0"},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch(
            "broker.services.file_processor.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            result = await processor._is_target_format(wav_path)

        assert result is False

    @pytest.mark.asyncio
    async def test_wav_stereo_not_target(self, processor):
        """Test that stereo WAV is not target format."""
        wav_path = Path("/tmp/test.wav")

        ffprobe_output = json.dumps({
            "streams": [{
                "codec_type": "audio",
                "sample_rate": "16000",
                "channels": 2,  # Stereo
            }],
            "format": {"duration": "60.0"},
        })

        mock_process = AsyncMock()
        mock_process.returncode = 0
        mock_process.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

        with patch(
            "broker.services.file_processor.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            result = await processor._is_target_format(wav_path)

        assert result is False

    @pytest.mark.asyncio
    async def test_ffprobe_error_returns_false(self, processor):
        """Test that ffprobe errors return False (needs conversion)."""
        wav_path = Path("/tmp/test.wav")

        with patch.object(
            processor, "_get_audio_info", side_effect=FileProcessingError("ffprobe failed")
        ):
            result = await processor._is_target_format(wav_path)

        assert result is False


class TestExtractAudioPassthrough:
    """Test _extract_audio passthrough mode."""

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.ffmpeg_path = "ffmpeg"
        settings.ffprobe_path = "ffprobe"
        settings.audio_format = "wav"
        settings.audio_sample_rate = 16000
        settings.audio_channels = 1
        return settings

    @pytest.fixture
    def mock_storage(self, tmp_path):
        storage = MagicMock()
        dest_path = tmp_path / "source.wav"
        storage.get_source_path.return_value = dest_path
        storage.save_source_audio = AsyncMock()
        return storage

    @pytest.fixture
    def processor(self, mock_settings, mock_storage):
        return FileProcessor(settings=mock_settings, storage=mock_storage)

    @pytest.mark.asyncio
    async def test_passthrough_copies_file(self, processor, mock_storage, tmp_path):
        """Test that target format files are copied without ffmpeg."""
        # Create source file
        source_path = tmp_path / "input.wav"
        source_path.write_bytes(b"fake wav content")
        file_id = uuid4()

        # Mock is_target_format to return True
        with patch.object(processor, "_is_target_format", return_value=True):
            with patch.object(processor, "_get_audio_info") as mock_info:
                mock_info.return_value = AudioInfo(
                    duration_seconds=60.0,
                    sample_rate=TARGET_SAMPLE_RATE,
                    channels=TARGET_CHANNELS,
                    format=TARGET_FORMAT,
                    path=source_path,
                )

                result = await processor._extract_audio(source_path, file_id)

        assert result.sample_rate == TARGET_SAMPLE_RATE
        assert result.channels == TARGET_CHANNELS
        assert result.format == TARGET_FORMAT
        # File should be copied to storage location
        dest_path = mock_storage.get_source_path(file_id)
        assert dest_path.read_bytes() == b"fake wav content"

    @pytest.mark.asyncio
    async def test_passthrough_no_ffmpeg_call(self, processor, mock_storage, tmp_path):
        """Test that passthrough mode doesn't call ffmpeg."""
        source_path = tmp_path / "input.wav"
        source_path.write_bytes(b"fake wav content")
        file_id = uuid4()

        with patch.object(processor, "_is_target_format", return_value=True):
            with patch.object(processor, "_get_audio_info") as mock_info:
                mock_info.return_value = AudioInfo(
                    duration_seconds=60.0,
                    sample_rate=16000,
                    channels=1,
                    format="wav",
                    path=source_path,
                )

                with patch(
                    "broker.services.file_processor.asyncio.create_subprocess_exec"
                ) as mock_exec:
                    await processor._extract_audio(source_path, file_id)

                    # ffmpeg should NOT be called in passthrough mode
                    mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_target_uses_ffmpeg(self, processor, mock_storage):
        """Test that non-target format files use ffmpeg."""
        source_path = Path("/tmp/video.mp4")
        file_id = uuid4()

        with patch.object(processor, "_is_target_format", return_value=False):
            # Mock ffmpeg process
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_process.communicate = AsyncMock(return_value=(b"", b""))

            # Mock ffprobe for _get_audio_info
            ffprobe_output = json.dumps({
                "streams": [{"codec_type": "audio", "sample_rate": "16000", "channels": 1}],
                "format": {"duration": "30.0"},
            })
            mock_ffprobe = AsyncMock()
            mock_ffprobe.returncode = 0
            mock_ffprobe.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

            with patch(
                "broker.services.file_processor.asyncio.create_subprocess_exec"
            ) as mock_exec:
                mock_exec.side_effect = [mock_process, mock_ffprobe]

                with patch("broker.services.file_processor.tempfile.NamedTemporaryFile"):
                    with patch.object(Path, "exists", return_value=False):
                        with patch.object(Path, "unlink"):
                            await processor._extract_audio(source_path, file_id)

                # ffmpeg SHOULD be called for non-target format
                assert mock_exec.call_count >= 1

    @pytest.mark.asyncio
    async def test_video_files_always_use_ffmpeg(self, processor, mock_storage):
        """Test that video files never use passthrough."""
        source_path = Path("/tmp/video.mp4")
        file_id = uuid4()

        # is_audio returns False for video, so _is_target_format should not be checked
        with patch.object(processor, "_is_target_format") as mock_is_target:
            # Mock ffmpeg process
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_process.communicate = AsyncMock(return_value=(b"", b""))

            ffprobe_output = json.dumps({
                "streams": [{"codec_type": "audio", "sample_rate": "16000", "channels": 1}],
                "format": {"duration": "30.0"},
            })
            mock_ffprobe = AsyncMock()
            mock_ffprobe.returncode = 0
            mock_ffprobe.communicate = AsyncMock(return_value=(ffprobe_output.encode(), b""))

            with patch(
                "broker.services.file_processor.asyncio.create_subprocess_exec"
            ) as mock_exec:
                mock_exec.side_effect = [mock_process, mock_ffprobe]

                with patch("broker.services.file_processor.tempfile.NamedTemporaryFile"):
                    with patch.object(Path, "exists", return_value=False):
                        with patch.object(Path, "unlink"):
                            await processor._extract_audio(source_path, file_id)

            # _is_target_format should not be called for video files
            mock_is_target.assert_not_called()


# Integration tests that require ffmpeg would be marked with @pytest.mark.integration
# and skipped in CI if ffmpeg is not available


@pytest.mark.integration
class TestFileProcessorIntegration:
    """Integration tests for FileProcessor.

    These tests require ffmpeg to be installed.
    Run with: pytest -m integration
    """

    @pytest.mark.asyncio
    async def test_process_real_audio_file(
        self,
        test_settings,
        storage_service,
    ) -> None:
        """Test processing a real audio file with ffmpeg."""
        # This test would use actual ffmpeg
        # Skipped in unit tests, run with pytest -m integration
