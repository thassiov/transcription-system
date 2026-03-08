"""Tests for audio extraction."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from client.config import Settings, configure
from client.extractor import (
    TARGET_CHANNELS,
    TARGET_FORMAT,
    TARGET_SAMPLE_RATE,
    AudioInfo,
    ExtractionError,
    cleanup_audio,
    extract_audio,
    get_duration,
    get_media_info,
    is_target_format,
)


@pytest.fixture
def mock_settings(tmp_path: Path) -> None:
    """Configure settings for tests."""
    configure(
        Settings(
            registry_dir=tmp_path,
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
            audio_format="wav",
            audio_sample_rate=16000,
            audio_channels=1,
        )
    )


class TestGetMediaInfo:
    """Test get_media_info function."""

    @pytest.mark.asyncio
    async def test_success(self, mock_settings: None, tmp_path: Path) -> None:
        """Test successful media info retrieval."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        ffprobe_output = {
            "format": {"duration": "120.5", "size": "1024000"},
            "streams": [
                {"codec_type": "audio", "sample_rate": "44100", "channels": 2},
            ],
        }

        with patch("asyncio.create_subprocess_exec") as mock_exec:
            mock_proc = AsyncMock()
            mock_proc.communicate = AsyncMock(
                return_value=(json.dumps(ffprobe_output).encode(), b"")
            )
            mock_proc.returncode = 0
            mock_exec.return_value = mock_proc

            info = await get_media_info(input_file)

            assert info["format"]["duration"] == "120.5"
            assert len(info["streams"]) == 1

    @pytest.mark.asyncio
    async def test_ffprobe_error(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that ffprobe error raises ExtractionError."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        with patch("asyncio.create_subprocess_exec") as mock_exec:
            mock_proc = AsyncMock()
            mock_proc.communicate = AsyncMock(return_value=(b"", b"Error: invalid input"))
            mock_proc.returncode = 1
            mock_exec.return_value = mock_proc

            with pytest.raises(ExtractionError, match="ffprobe failed"):
                await get_media_info(input_file)

    @pytest.mark.asyncio
    async def test_invalid_json(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that invalid JSON raises ExtractionError."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        with patch("asyncio.create_subprocess_exec") as mock_exec:
            mock_proc = AsyncMock()
            mock_proc.communicate = AsyncMock(return_value=(b"not valid json", b""))
            mock_proc.returncode = 0
            mock_exec.return_value = mock_proc

            with pytest.raises(ExtractionError, match="Invalid ffprobe output"):
                await get_media_info(input_file)


class TestGetDuration:
    """Test get_duration function."""

    @pytest.mark.asyncio
    async def test_duration_from_format(self, mock_settings: None, tmp_path: Path) -> None:
        """Test getting duration from format section."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {"duration": "120.5"},
                "streams": [],
            }

            duration = await get_duration(input_file)
            assert duration == 120.5

    @pytest.mark.asyncio
    async def test_duration_from_stream(self, mock_settings: None, tmp_path: Path) -> None:
        """Test getting duration from audio stream."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {},  # No duration in format
                "streams": [
                    {"codec_type": "audio", "duration": "90.0"},
                ],
            }

            duration = await get_duration(input_file)
            assert duration == 90.0

    @pytest.mark.asyncio
    async def test_no_duration_raises(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that missing duration raises ExtractionError."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {},
                "streams": [],
            }

            with pytest.raises(ExtractionError, match="Could not determine"):
                await get_duration(input_file)


class TestExtractAudio:
    """Test extract_audio function."""

    @pytest.mark.asyncio
    async def test_extraction_success(self, mock_settings: None, tmp_path: Path) -> None:
        """Test successful audio extraction."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        # Create expected output file
        expected_output = output_dir / "video.wav"

        with patch("client.extractor.get_duration") as mock_duration:
            mock_duration.return_value = 60.0

            with patch("asyncio.create_subprocess_exec") as mock_exec:
                # Mock ffmpeg process
                mock_proc = AsyncMock()

                # Mock stdout for progress
                async def mock_readline():
                    return b""

                mock_proc.stdout = MagicMock()
                mock_proc.stdout.readline = mock_readline
                mock_proc.communicate = AsyncMock(return_value=(b"", b""))
                mock_proc.returncode = 0
                mock_exec.return_value = mock_proc

                # Create output file to simulate ffmpeg success
                expected_output.write_bytes(b"fake audio")

                with patch("client.extractor.get_media_info") as mock_info:
                    mock_info.return_value = {
                        "format": {"duration": "60.0"},
                        "streams": [
                            {"codec_type": "audio", "sample_rate": "16000", "channels": 1},
                        ],
                    }

                    result = await extract_audio(input_file, output_dir)

                    assert isinstance(result, AudioInfo)
                    assert result.path == expected_output
                    assert result.format == "wav"

    @pytest.mark.asyncio
    async def test_extraction_failure(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that ffmpeg failure raises ExtractionError."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        with patch("client.extractor.get_duration") as mock_duration:
            mock_duration.return_value = 60.0

            with patch("asyncio.create_subprocess_exec") as mock_exec:
                mock_proc = AsyncMock()
                mock_proc.stdout = MagicMock()
                mock_proc.stdout.readline = AsyncMock(return_value=b"")
                mock_proc.communicate = AsyncMock(return_value=(b"", b"Error encoding"))
                mock_proc.returncode = 1
                mock_exec.return_value = mock_proc

                with pytest.raises(ExtractionError, match="ffmpeg failed"):
                    await extract_audio(input_file, output_dir)


class TestCleanupAudio:
    """Test cleanup_audio function."""

    @pytest.mark.asyncio
    async def test_cleanup_existing_file(self, tmp_path: Path) -> None:
        """Test cleaning up existing audio file."""
        audio_file = tmp_path / "audio.wav"
        audio_file.write_bytes(b"audio content")

        await cleanup_audio(audio_file)

        assert not audio_file.exists()

    @pytest.mark.asyncio
    async def test_cleanup_nonexistent_file(self, tmp_path: Path) -> None:
        """Test cleanup of non-existent file is safe."""
        audio_file = tmp_path / "nonexistent.wav"

        # Should not raise
        await cleanup_audio(audio_file)

    @pytest.mark.asyncio
    async def test_cleanup_removes_temp_dir(self, tmp_path: Path) -> None:
        """Test cleanup removes empty temp directory."""
        temp_dir = tmp_path / "echo_audio_12345"
        temp_dir.mkdir()
        audio_file = temp_dir / "audio.wav"
        audio_file.write_bytes(b"audio")

        await cleanup_audio(audio_file)

        assert not audio_file.exists()
        assert not temp_dir.exists()

    @pytest.mark.asyncio
    async def test_cleanup_keeps_nonempty_dir(self, tmp_path: Path) -> None:
        """Test cleanup keeps directory with other files."""
        temp_dir = tmp_path / "echo_audio_12345"
        temp_dir.mkdir()
        audio_file = temp_dir / "audio.wav"
        audio_file.write_bytes(b"audio")
        other_file = temp_dir / "other.txt"
        other_file.write_text("other")

        await cleanup_audio(audio_file)

        assert not audio_file.exists()
        assert temp_dir.exists()  # Not removed because not empty
        assert other_file.exists()


class TestAudioInfo:
    """Test AudioInfo dataclass."""

    def test_creation(self, tmp_path: Path) -> None:
        """Test creating AudioInfo."""
        audio_path = tmp_path / "audio.wav"

        info = AudioInfo(
            path=audio_path,
            duration=120.5,
            sample_rate=16000,
            channels=1,
            format="wav",
            size_bytes=1024000,
        )

        assert info.path == audio_path
        assert info.duration == 120.5
        assert info.sample_rate == 16000
        assert info.channels == 1
        assert info.format == "wav"
        assert info.size_bytes == 1024000


class TestExtractionError:
    """Test ExtractionError exception."""

    def test_error_message(self) -> None:
        """Test error message."""
        error = ExtractionError("Test error")
        assert str(error) == "Test error"


class TestIsTargetFormat:
    """Test is_target_format function."""

    @pytest.mark.asyncio
    async def test_wav_16k_mono_is_target(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that WAV 16kHz mono is recognized as target format."""
        wav_file = tmp_path / "audio.wav"
        wav_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {"duration": "60.0"},
                "streams": [
                    {
                        "codec_type": "audio",
                        "sample_rate": "16000",
                        "channels": 1,
                    },
                ],
            }

            result = await is_target_format(wav_file)
            assert result is True

    @pytest.mark.asyncio
    async def test_non_wav_not_target(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that non-WAV files are not target format."""
        mp3_file = tmp_path / "audio.mp3"
        mp3_file.touch()

        # Should return False without even calling ffprobe
        result = await is_target_format(mp3_file)
        assert result is False

    @pytest.mark.asyncio
    async def test_wav_wrong_sample_rate_not_target(
        self, mock_settings: None, tmp_path: Path
    ) -> None:
        """Test that WAV with wrong sample rate is not target format."""
        wav_file = tmp_path / "audio.wav"
        wav_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {"duration": "60.0"},
                "streams": [
                    {
                        "codec_type": "audio",
                        "sample_rate": "44100",  # Wrong sample rate
                        "channels": 1,
                    },
                ],
            }

            result = await is_target_format(wav_file)
            assert result is False

    @pytest.mark.asyncio
    async def test_wav_stereo_not_target(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that stereo WAV is not target format."""
        wav_file = tmp_path / "audio.wav"
        wav_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.return_value = {
                "format": {"duration": "60.0"},
                "streams": [
                    {
                        "codec_type": "audio",
                        "sample_rate": "16000",
                        "channels": 2,  # Stereo
                    },
                ],
            }

            result = await is_target_format(wav_file)
            assert result is False

    @pytest.mark.asyncio
    async def test_ffprobe_error_returns_false(
        self, mock_settings: None, tmp_path: Path
    ) -> None:
        """Test that ffprobe errors return False (needs conversion)."""
        wav_file = tmp_path / "audio.wav"
        wav_file.touch()

        with patch("client.extractor.get_media_info") as mock_info:
            mock_info.side_effect = ExtractionError("ffprobe failed")

            result = await is_target_format(wav_file)
            assert result is False


class TestExtractAudioPassthrough:
    """Test extract_audio passthrough mode."""

    @pytest.mark.asyncio
    async def test_passthrough_copies_file(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that target format files are copied without ffmpeg."""
        input_file = tmp_path / "audio.wav"
        input_file.write_bytes(b"fake wav content")
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        with patch("client.extractor.is_target_format") as mock_is_target:
            mock_is_target.return_value = True

            with patch("client.extractor.get_media_info") as mock_info:
                mock_info.return_value = {
                    "format": {"duration": "60.0"},
                    "streams": [
                        {
                            "codec_type": "audio",
                            "sample_rate": "16000",
                            "channels": 1,
                        },
                    ],
                }

                result = await extract_audio(input_file, output_dir)

                assert result.path == output_dir / "audio.wav"
                assert result.format == TARGET_FORMAT
                assert result.sample_rate == TARGET_SAMPLE_RATE
                assert result.channels == TARGET_CHANNELS
                # File should be copied
                assert (output_dir / "audio.wav").read_bytes() == b"fake wav content"

    @pytest.mark.asyncio
    async def test_passthrough_no_ffmpeg_call(
        self, mock_settings: None, tmp_path: Path
    ) -> None:
        """Test that passthrough mode doesn't call ffmpeg."""
        input_file = tmp_path / "audio.wav"
        input_file.write_bytes(b"fake wav content")
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        with patch("client.extractor.is_target_format") as mock_is_target:
            mock_is_target.return_value = True

            with patch("client.extractor.get_media_info") as mock_info:
                mock_info.return_value = {
                    "format": {"duration": "60.0"},
                    "streams": [
                        {"codec_type": "audio", "sample_rate": "16000", "channels": 1},
                    ],
                }

                with patch("asyncio.create_subprocess_exec") as mock_exec:
                    await extract_audio(input_file, output_dir)

                    # ffmpeg should NOT be called in passthrough mode
                    mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_target_uses_ffmpeg(self, mock_settings: None, tmp_path: Path) -> None:
        """Test that non-target format files use ffmpeg."""
        input_file = tmp_path / "video.mp4"
        input_file.touch()
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        expected_output = output_dir / "video.wav"

        with patch("client.extractor.is_target_format") as mock_is_target:
            mock_is_target.return_value = False

            with patch("client.extractor.get_duration") as mock_duration:
                mock_duration.return_value = 60.0

                with patch("asyncio.create_subprocess_exec") as mock_exec:
                    mock_proc = AsyncMock()
                    mock_proc.stdout = MagicMock()
                    mock_proc.stdout.readline = AsyncMock(return_value=b"")
                    mock_proc.communicate = AsyncMock(return_value=(b"", b""))
                    mock_proc.returncode = 0
                    mock_exec.return_value = mock_proc

                    expected_output.write_bytes(b"converted audio")

                    with patch("client.extractor.get_media_info") as mock_info:
                        mock_info.return_value = {
                            "format": {"duration": "60.0"},
                            "streams": [
                                {"codec_type": "audio", "sample_rate": "16000", "channels": 1},
                            ],
                        }

                        await extract_audio(input_file, output_dir)

                        # ffmpeg SHOULD be called for non-target format
                        mock_exec.assert_called_once()
