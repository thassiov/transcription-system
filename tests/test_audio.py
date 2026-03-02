"""
Unit tests for orchestrator/audio.py

Tests audio extraction with both real ffmpeg calls and mocked subprocess.
"""

import sys
import os
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# Add orchestrator to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'orchestrator'))

from audio import (
    extract_audio,
    needs_extraction,
    prepare_audio_for_transcription,
    get_audio_duration,
    AUDIO_EXTENSIONS,
    VIDEO_EXTENSIONS,
)


# ---------------------------------------------------------------------------
# needs_extraction
# ---------------------------------------------------------------------------

class TestNeedsExtraction:
    def test_video_formats_need_extraction(self):
        for ext in VIDEO_EXTENSIONS:
            assert needs_extraction(Path(f"test{ext}")) is True
    
    def test_audio_formats_dont_need_extraction(self):
        for ext in AUDIO_EXTENSIONS:
            assert needs_extraction(Path(f"test{ext}")) is False
    
    def test_case_insensitive(self):
        assert needs_extraction(Path("test.MP4")) is True
        assert needs_extraction(Path("test.FLAC")) is False
    
    def test_unknown_extension(self):
        # Unknown extensions don't match either set
        assert needs_extraction(Path("test.xyz")) is False


# ---------------------------------------------------------------------------
# get_audio_duration
# ---------------------------------------------------------------------------

class TestGetAudioDuration:
    def test_returns_duration_for_valid_file(self, tmp_path):
        # Create a minimal valid audio file
        audio = tmp_path / "test.wav"
        # WAV header for 1 second of silence at 16kHz mono
        # This is a minimal valid WAV file
        sample_rate = 16000
        num_samples = sample_rate  # 1 second
        data_size = num_samples * 2  # 16-bit samples
        
        header = bytearray(44)
        # RIFF header
        header[0:4] = b'RIFF'
        header[4:8] = (36 + data_size).to_bytes(4, 'little')
        header[8:12] = b'WAVE'
        # fmt chunk
        header[12:16] = b'fmt '
        header[16:20] = (16).to_bytes(4, 'little')  # chunk size
        header[20:22] = (1).to_bytes(2, 'little')   # PCM format
        header[22:24] = (1).to_bytes(2, 'little')   # mono
        header[24:28] = sample_rate.to_bytes(4, 'little')
        header[28:32] = (sample_rate * 2).to_bytes(4, 'little')  # byte rate
        header[32:34] = (2).to_bytes(2, 'little')   # block align
        header[34:36] = (16).to_bytes(2, 'little')  # bits per sample
        # data chunk
        header[36:40] = b'data'
        header[40:44] = data_size.to_bytes(4, 'little')
        
        audio.write_bytes(bytes(header) + b'\x00' * data_size)
        
        duration = get_audio_duration(audio)
        assert duration is not None
        assert 0.9 <= duration <= 1.1  # Allow some tolerance
    
    def test_returns_none_for_invalid_file(self, tmp_path):
        invalid = tmp_path / "invalid.mp3"
        invalid.write_bytes(b"not a real audio file")
        duration = get_audio_duration(invalid)
        # Should return None or handle gracefully
        # (ffprobe may return 0 or fail)
        assert duration is None or duration == 0
    
    def test_returns_none_for_nonexistent_file(self):
        duration = get_audio_duration(Path("/nonexistent/file.mp3"))
        assert duration is None


# ---------------------------------------------------------------------------
# extract_audio
# ---------------------------------------------------------------------------

class TestExtractAudio:
    def test_file_not_found_raises(self):
        with pytest.raises(FileNotFoundError):
            extract_audio(Path("/nonexistent/video.mp4"))
    
    def test_invalid_format_raises(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        with pytest.raises(ValueError, match="Unsupported format"):
            extract_audio(video, format="xyz")
    
    def test_creates_output_file(self, tmp_path):
        # Create a minimal valid video file (or mock ffmpeg)
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        output = tmp_path / "output.flac"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            # Create the output file to simulate ffmpeg
            output.write_bytes(b"fake audio")
            
            result = extract_audio(video, output)
            
            assert result == output
            assert mock_run.called
    
    def test_ffmpeg_failure_raises(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=1,
                stdout="",
                stderr="ffmpeg error: invalid input"
            )
            
            with pytest.raises(subprocess.CalledProcessError):
                extract_audio(video, tmp_path / "output.flac")
    
    def test_default_parameters(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            # Create temp output
            with patch('tempfile.mktemp', return_value=str(tmp_path / "temp.flac")):
                (tmp_path / "temp.flac").write_bytes(b"audio")
                extract_audio(video)
            
            # Check ffmpeg was called with correct args
            call_args = mock_run.call_args[0][0]
            assert "ffmpeg" in call_args
            assert "-vn" in call_args  # No video
            assert "-ac" in call_args  # Audio channels
            assert "1" in call_args    # Mono
            assert "-ar" in call_args  # Sample rate
            assert "16000" in call_args
    
    def test_format_flac(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")
        output = tmp_path / "out.flac"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            output.write_bytes(b"audio")
            extract_audio(video, output, format="flac")
            
            call_args = mock_run.call_args[0][0]
            assert "-c:a" in call_args
            idx = call_args.index("-c:a")
            assert call_args[idx + 1] == "flac"
    
    def test_format_wav(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")
        output = tmp_path / "out.wav"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            output.write_bytes(b"audio")
            extract_audio(video, output, format="wav")
            
            call_args = mock_run.call_args[0][0]
            assert "pcm_s16le" in call_args
    
    def test_format_mp3(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")
        output = tmp_path / "out.mp3"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            output.write_bytes(b"audio")
            extract_audio(video, output, format="mp3")
            
            call_args = mock_run.call_args[0][0]
            assert "libmp3lame" in call_args
    
    def test_stereo_option(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")
        output = tmp_path / "out.flac"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            output.write_bytes(b"audio")
            extract_audio(video, output, mono=False)
            
            call_args = mock_run.call_args[0][0]
            # -ac should not be present when mono=False
            assert "-ac" not in call_args
    
    def test_custom_sample_rate(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")
        output = tmp_path / "out.flac"
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            output.write_bytes(b"audio")
            extract_audio(video, output, sample_rate=44100)
            
            call_args = mock_run.call_args[0][0]
            assert "44100" in call_args


# ---------------------------------------------------------------------------
# prepare_audio_for_transcription
# ---------------------------------------------------------------------------

class TestPrepareAudioForTranscription:
    def test_audio_file_returns_original(self, tmp_path):
        audio = tmp_path / "test.flac"
        audio.write_bytes(b"fake audio")
        
        result_path, is_temp = prepare_audio_for_transcription(audio)
        
        assert result_path == audio
        assert is_temp is False
    
    def test_video_file_extracts_audio(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        
        with patch('audio.extract_audio') as mock_extract:
            extracted = tmp_path / "extracted.flac"
            extracted.write_bytes(b"audio")
            mock_extract.return_value = extracted
            
            result_path, is_temp = prepare_audio_for_transcription(video)
            
            assert is_temp is True
            assert mock_extract.called
    
    def test_uses_temp_dir_if_provided(self, tmp_path):
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video")
        temp_dir = tmp_path / "custom_temp"
        temp_dir.mkdir()
        
        with patch('audio.extract_audio') as mock_extract:
            extracted = temp_dir / "test.flac"
            extracted.write_bytes(b"audio")
            mock_extract.return_value = extracted
            
            prepare_audio_for_transcription(video, temp_dir=temp_dir)
            
            # Check extract_audio was called with path in temp_dir
            call_args = mock_extract.call_args
            output_path = call_args[0][1] if len(call_args[0]) > 1 else call_args[1].get('output_path')
            assert temp_dir in output_path.parents or output_path.parent == temp_dir
    
    def test_all_audio_extensions_return_original(self, tmp_path):
        for ext in AUDIO_EXTENSIONS:
            audio = tmp_path / f"test{ext}"
            audio.write_bytes(b"fake")
            
            result_path, is_temp = prepare_audio_for_transcription(audio)
            
            assert result_path == audio, f"Failed for extension {ext}"
            assert is_temp is False, f"Failed for extension {ext}"
    
    def test_all_video_extensions_extract(self, tmp_path):
        for ext in VIDEO_EXTENSIONS:
            video = tmp_path / f"test{ext}"
            video.write_bytes(b"fake")
            
            with patch('audio.extract_audio') as mock_extract:
                extracted = tmp_path / "out.flac"
                extracted.write_bytes(b"audio")
                mock_extract.return_value = extracted
                
                _, is_temp = prepare_audio_for_transcription(video)
                
                assert is_temp is True, f"Failed for extension {ext}"
                assert mock_extract.called, f"Failed for extension {ext}"


# ---------------------------------------------------------------------------
# Integration tests (require ffmpeg)
# ---------------------------------------------------------------------------

@pytest.mark.integration
class TestIntegration:
    """These tests require ffmpeg to be installed."""
    
    def test_extract_real_audio(self, tmp_path):
        """Create a real audio file and extract it."""
        # Create a minimal WAV file
        audio = tmp_path / "test.wav"
        sample_rate = 16000
        num_samples = sample_rate  # 1 second
        data_size = num_samples * 2
        
        header = bytearray(44)
        header[0:4] = b'RIFF'
        header[4:8] = (36 + data_size).to_bytes(4, 'little')
        header[8:12] = b'WAVE'
        header[12:16] = b'fmt '
        header[16:20] = (16).to_bytes(4, 'little')
        header[20:22] = (1).to_bytes(2, 'little')
        header[22:24] = (1).to_bytes(2, 'little')
        header[24:28] = sample_rate.to_bytes(4, 'little')
        header[28:32] = (sample_rate * 2).to_bytes(4, 'little')
        header[32:34] = (2).to_bytes(2, 'little')
        header[34:36] = (16).to_bytes(2, 'little')
        header[36:40] = b'data'
        header[40:44] = data_size.to_bytes(4, 'little')
        
        audio.write_bytes(bytes(header) + b'\x00' * data_size)
        
        # Extract to FLAC
        output = tmp_path / "output.flac"
        result = extract_audio(audio, output, format="flac")
        
        assert result.exists()
        assert result.stat().st_size > 0
