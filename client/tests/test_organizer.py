"""Tests for output organization."""

import json
from pathlib import Path

import pytest

from client.broker_client import TranscriptionResult
from client.config import Settings, configure
from client.organizer import (
    build_metadata,
    get_output_dir_for_file,
    is_already_organized,
    organize_output,
    output_exists,
)


@pytest.fixture
def sample_result() -> TranscriptionResult:
    """Create a sample transcription result."""
    return TranscriptionResult(
        job_id=123,
        file_id="file-uuid-123",
        language="en",
        speakers=["SPEAKER_00", "SPEAKER_01"],
        word_count=500,
        segment_count=25,
        files={
            "json": '{"segments": []}',
            "srt": "1\n00:00:00,000 --> 00:00:05,000\nHello world\n",
            "txt": "[00:00:00] Hello world",
        },
        metadata={
            "broker_url": "http://broker:8080",
            "source": {"duration_seconds": 120.5},
            "processing": {
                "created_at": "2026-03-05T10:00:00Z",
                "completed_at": "2026-03-05T10:02:00Z",
                "processing_time_seconds": 120,
            },
        },
    )


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """Create a temporary data directory."""
    data = tmp_path / "data"
    data.mkdir()
    return data


class TestOrganizeOutput:
    """Test organize_output function."""

    def test_creates_output_directory(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test that output directory is created."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        configure(Settings(move_original=False))
        output_dir = organize_output(video, sample_result, move_original=False)

        assert output_dir.exists()
        assert output_dir.name == "recording"
        assert output_dir.parent == data_dir

    def test_saves_transcript_files(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test that transcript files are saved."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        output_dir = organize_output(video, sample_result, move_original=False)

        assert (output_dir / "transcript.json").exists()
        assert (output_dir / "transcript.srt").exists()
        assert (output_dir / "transcript.txt").exists()

        # Check content
        json_content = (output_dir / "transcript.json").read_text()
        assert json_content == '{"segments": []}'

    def test_saves_metadata(self, data_dir: Path, sample_result: TranscriptionResult) -> None:
        """Test that metadata file is saved."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        output_dir = organize_output(video, sample_result, move_original=False)

        metadata_path = output_dir / "metadata.json"
        assert metadata_path.exists()

        metadata = json.loads(metadata_path.read_text())
        assert metadata["job_id"] == 123
        assert metadata["file_id"] == "file-uuid-123"
        assert metadata["original_file"] == "recording.mp4"
        assert metadata["result"]["language"] == "en"
        assert metadata["result"]["speakers"] == ["SPEAKER_00", "SPEAKER_01"]

    def test_moves_original_when_configured(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test that original file is moved when configured."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        configure(Settings(move_original=True))
        output_dir = organize_output(video, sample_result, move_original=True)

        # Original should be moved
        assert not video.exists()
        assert (output_dir / "recording.mp4").exists()
        assert (output_dir / "recording.mp4").read_bytes() == b"video content"

    def test_keeps_original_when_not_configured(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test that original file is kept when not configured."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        output_dir = organize_output(video, sample_result, move_original=False)

        # Original should still exist
        assert video.exists()
        # Should not be duplicated in output
        assert not (output_dir / "recording.mp4").exists()

    def test_handles_existing_output_dir(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test that existing output directory is handled."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"video content")

        # Pre-create output directory
        output_dir = data_dir / "recording"
        output_dir.mkdir()

        result_dir = organize_output(video, sample_result, move_original=False)

        assert result_dir == output_dir
        assert (result_dir / "transcript.json").exists()


class TestBuildMetadata:
    """Test build_metadata function."""

    def test_builds_complete_metadata(
        self, data_dir: Path, sample_result: TranscriptionResult
    ) -> None:
        """Test building complete metadata."""
        video = data_dir / "recording.mp4"
        video.write_bytes(b"x" * 1024)

        metadata = build_metadata(video, sample_result)

        assert metadata["original_file"] == "recording.mp4"
        assert metadata["job_id"] == 123
        assert metadata["file_id"] == "file-uuid-123"
        assert metadata["broker_url"] == "http://broker:8080"
        assert metadata["source"]["file_size_bytes"] == 1024
        assert metadata["source"]["format"] == "mp4"
        assert metadata["result"]["language"] == "en"
        assert metadata["result"]["word_count"] == 500

    def test_handles_missing_file(self, sample_result: TranscriptionResult) -> None:
        """Test handling when original file doesn't exist."""
        video = Path("/nonexistent/video.mp4")

        metadata = build_metadata(video, sample_result)

        assert metadata["original_file"] == "video.mp4"
        assert metadata["source"]["file_size_bytes"] is None


class TestIsAlreadyOrganized:
    """Test is_already_organized function."""

    def test_detects_organized_directory(self, data_dir: Path) -> None:
        """Test detecting files in organized directories."""
        output_dir = data_dir / "recording"
        output_dir.mkdir()
        (output_dir / "transcript.json").touch()
        video = output_dir / "recording.mp4"
        video.touch()

        assert is_already_organized(video) is True

    def test_detects_unorganized_file(self, data_dir: Path) -> None:
        """Test detecting unorganized files."""
        video = data_dir / "recording.mp4"
        video.touch()

        assert is_already_organized(video) is False


class TestOutputExists:
    """Test output_exists function."""

    def test_output_exists_with_transcript(self, data_dir: Path) -> None:
        """Test detecting existing output."""
        video = data_dir / "recording.mp4"
        video.touch()

        output_dir = data_dir / "recording"
        output_dir.mkdir()
        (output_dir / "transcript.json").touch()

        assert output_exists(video) is True

    def test_output_not_exists(self, data_dir: Path) -> None:
        """Test when output doesn't exist."""
        video = data_dir / "recording.mp4"
        video.touch()

        assert output_exists(video) is False

    def test_output_dir_empty(self, data_dir: Path) -> None:
        """Test when output dir exists but is empty."""
        video = data_dir / "recording.mp4"
        video.touch()

        output_dir = data_dir / "recording"
        output_dir.mkdir()

        assert output_exists(video) is False


class TestGetOutputDirForFile:
    """Test get_output_dir_for_file function."""

    def test_returns_correct_path(self) -> None:
        """Test that correct output path is returned."""
        video = Path("/data/recording.mp4")
        output_dir = get_output_dir_for_file(video)

        assert output_dir == Path("/data/recording")

    def test_handles_complex_names(self) -> None:
        """Test handling complex filenames."""
        video = Path("/data/2026-03-05 Meeting Recording.mkv")
        output_dir = get_output_dir_for_file(video)

        assert output_dir == Path("/data/2026-03-05 Meeting Recording")
