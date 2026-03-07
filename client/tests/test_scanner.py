"""Tests for directory scanning."""

from pathlib import Path

import pytest

from client.config import Settings, configure
from client.registry import FileStatus, Registry
from client.scanner import (
    is_in_output_dir,
    is_supported_file,
    scan_directory,
    sync_with_registry,
)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """Create a temporary data directory."""
    return tmp_path / "data"


@pytest.fixture
def temp_registry(tmp_path: Path) -> Registry:
    """Create a registry with a temporary database."""
    configure(Settings(registry_dir=tmp_path))
    return Registry(db_path=tmp_path / "test_registry.db")


class TestIsSupportedFile:
    """Test is_supported_file function."""

    def test_video_files(self, tmp_path: Path) -> None:
        """Test that video files are supported."""
        for ext in [".mp4", ".mkv", ".webm", ".mov", ".avi"]:
            video = tmp_path / f"video{ext}"
            video.touch()
            assert is_supported_file(video) is True

    def test_audio_files(self, tmp_path: Path) -> None:
        """Test that audio files are supported."""
        for ext in [".mp3", ".wav", ".flac", ".m4a", ".ogg"]:
            audio = tmp_path / f"audio{ext}"
            audio.touch()
            assert is_supported_file(audio) is True

    def test_unsupported_files(self, tmp_path: Path) -> None:
        """Test that unsupported files are rejected."""
        for ext in [".txt", ".pdf", ".jpg", ".doc"]:
            file = tmp_path / f"file{ext}"
            file.touch()
            assert is_supported_file(file) is False

    def test_directories_not_supported(self, tmp_path: Path) -> None:
        """Test that directories are not supported."""
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        assert is_supported_file(subdir) is False

    def test_case_insensitive(self, tmp_path: Path) -> None:
        """Test that extension check is case-insensitive."""
        video = tmp_path / "video.MP4"
        video.touch()
        assert is_supported_file(video) is True


class TestIsInOutputDir:
    """Test is_in_output_dir function."""

    def test_top_level_file(self, data_dir: Path) -> None:
        """Test that top-level files are not in output dirs."""
        data_dir.mkdir(parents=True)
        video = data_dir / "video.mp4"
        video.touch()

        assert is_in_output_dir(video, data_dir) is False

    def test_file_in_output_dir_with_original(self, data_dir: Path) -> None:
        """Test file in output dir when original exists."""
        data_dir.mkdir(parents=True)

        # Create original file
        original = data_dir / "video.mp4"
        original.touch()

        # Create output directory
        output_dir = data_dir / "video"
        output_dir.mkdir()
        moved_video = output_dir / "video.mp4"
        moved_video.touch()

        # The moved video is in an output directory
        assert is_in_output_dir(moved_video, data_dir) is True

    def test_file_in_output_dir_with_transcript(self, data_dir: Path) -> None:
        """Test file in output dir with transcript files."""
        data_dir.mkdir(parents=True)

        # Create output directory with transcript
        output_dir = data_dir / "recording"
        output_dir.mkdir()
        (output_dir / "transcript.json").touch()
        video = output_dir / "recording.mkv"
        video.touch()

        assert is_in_output_dir(video, data_dir) is True

    def test_nested_regular_dir(self, data_dir: Path) -> None:
        """Test file in nested non-output directory."""
        data_dir.mkdir(parents=True)

        # Create a regular subdirectory (not an output dir)
        subdir = data_dir / "recordings"
        subdir.mkdir()
        video = subdir / "video.mp4"
        video.touch()

        # Not in output dir (no transcript files, no matching original)
        assert is_in_output_dir(video, data_dir) is False


class TestScanDirectory:
    """Test scan_directory function."""

    def test_finds_video_files(self, data_dir: Path) -> None:
        """Test that scan finds video files."""
        data_dir.mkdir(parents=True)
        (data_dir / "video1.mp4").touch()
        (data_dir / "video2.mkv").touch()
        (data_dir / "video3.webm").touch()

        # Configure settings
        configure(Settings(data_dir=data_dir))

        files = scan_directory(data_dir)
        assert len(files) == 3

    def test_ignores_unsupported_files(self, data_dir: Path) -> None:
        """Test that scan ignores unsupported files."""
        data_dir.mkdir(parents=True)
        (data_dir / "video.mp4").touch()
        (data_dir / "document.txt").touch()
        (data_dir / "image.jpg").touch()

        files = scan_directory(data_dir)
        assert len(files) == 1

    def test_skips_files_in_output_dirs(self, data_dir: Path) -> None:
        """Test that scan skips files in output directories."""
        data_dir.mkdir(parents=True)

        # Top-level video
        (data_dir / "video.mp4").touch()

        # Output directory with transcript
        output_dir = data_dir / "recording"
        output_dir.mkdir()
        (output_dir / "recording.mkv").touch()
        (output_dir / "transcript.json").touch()

        files = scan_directory(data_dir)
        assert len(files) == 1
        assert files[0].name == "video.mp4"

    def test_returns_sorted_list(self, data_dir: Path) -> None:
        """Test that files are returned sorted by name."""
        data_dir.mkdir(parents=True)
        (data_dir / "c_video.mp4").touch()
        (data_dir / "a_video.mp4").touch()
        (data_dir / "b_video.mp4").touch()

        files = scan_directory(data_dir)
        names = [f.name for f in files]
        assert names == ["a_video.mp4", "b_video.mp4", "c_video.mp4"]

    def test_empty_directory(self, data_dir: Path) -> None:
        """Test scanning empty directory."""
        data_dir.mkdir(parents=True)

        files = scan_directory(data_dir)
        assert files == []

    def test_nonexistent_directory(self, tmp_path: Path) -> None:
        """Test scanning non-existent directory."""
        nonexistent = tmp_path / "nonexistent"

        files = scan_directory(nonexistent)
        assert files == []


class TestSyncWithRegistry:
    """Test sync_with_registry function."""

    def test_registers_new_files(self, data_dir: Path, temp_registry: Registry) -> None:
        """Test that new files are registered."""
        data_dir.mkdir(parents=True)
        video1 = data_dir / "video1.mp4"
        video2 = data_dir / "video2.mp4"
        video1.write_bytes(b"test")
        video2.write_bytes(b"test")

        to_process, to_check = sync_with_registry(
            [video1, video2],
            temp_registry,
        )

        assert len(to_process) == 2
        assert len(to_check) == 0

        # Check registry has the files
        assert temp_registry.get_by_path(video1) is not None
        assert temp_registry.get_by_path(video2) is not None

    def test_skips_completed_files(self, data_dir: Path, temp_registry: Registry) -> None:
        """Test that completed files are skipped."""
        data_dir.mkdir(parents=True)
        video = data_dir / "video.mp4"
        video.write_bytes(b"test")

        # Add as completed
        temp_registry.add(video)
        temp_registry.mark_completed(video, data_dir / "output")

        to_process, to_check = sync_with_registry([video], temp_registry)

        assert len(to_process) == 0
        assert len(to_check) == 0

    def test_retries_failed_files(self, data_dir: Path, temp_registry: Registry) -> None:
        """Test that failed files are retried."""
        data_dir.mkdir(parents=True)
        video = data_dir / "video.mp4"
        video.write_bytes(b"test")

        # Add as failed
        temp_registry.add(video)
        temp_registry.mark_failed(video, "Previous error")

        to_process, _to_check = sync_with_registry([video], temp_registry)

        assert len(to_process) == 1
        assert to_process[0] == video

    def test_checks_processing_files(self, data_dir: Path, temp_registry: Registry) -> None:
        """Test that processing files are returned for checking."""
        data_dir.mkdir(parents=True)
        video = data_dir / "video.mp4"
        video.write_bytes(b"test")

        # Add as processing
        temp_registry.add(video)
        temp_registry.update_job(video, 123, "file-uuid-123", "http://broker")

        to_process, to_check = sync_with_registry([video], temp_registry)

        assert len(to_process) == 0
        assert len(to_check) == 1
        assert to_check[0].job_id == 123

    def test_retries_interrupted_extraction(self, data_dir: Path, temp_registry: Registry) -> None:
        """Test that interrupted extraction is retried."""
        data_dir.mkdir(parents=True)
        video = data_dir / "video.mp4"
        video.write_bytes(b"test")

        # Add as extracting (interrupted)
        temp_registry.add(video)
        temp_registry.update_status(video, FileStatus.EXTRACTING)

        to_process, _to_check = sync_with_registry([video], temp_registry)

        assert len(to_process) == 1

        # Status should be reset to pending
        record = temp_registry.get_by_path(video)
        assert record is not None
        assert record.status == FileStatus.PENDING
