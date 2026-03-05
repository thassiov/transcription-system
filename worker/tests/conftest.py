"""Pytest fixtures for worker tests."""

import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest

from worker.config import Settings, configure


@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    """Create a temporary directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def test_settings(temp_dir: Path) -> Settings:
    """Create test settings."""
    settings = Settings(
        database_url="postgresql://echo:echo@localhost:5432/echo_test",
        broker_url="http://localhost:8080",
        speaches_url="http://localhost:8000",
        temp_dir=temp_dir,
        log_format="console",
        log_level="DEBUG",
    )
    configure(settings)
    return settings


@pytest.fixture
def sample_transcript() -> dict:
    """Sample transcription result."""
    return {
        "text": "Hello world. How are you?",
        "language": "en",
        "duration": 5.0,
        "segments": [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "Hello world.",
                "speaker": "SPEAKER_00",
                "words": [
                    {"word": "Hello", "start": 0.0, "end": 0.5},
                    {"word": "world.", "start": 0.5, "end": 1.0},
                ],
            },
            {
                "start": 2.5,
                "end": 4.5,
                "text": "How are you?",
                "speaker": "SPEAKER_01",
                "words": [
                    {"word": "How", "start": 2.5, "end": 3.0},
                    {"word": "are", "start": 3.0, "end": 3.5},
                    {"word": "you?", "start": 3.5, "end": 4.0},
                ],
            },
        ],
        "speakers": ["SPEAKER_00", "SPEAKER_01"],
        "words": [
            {"word": "Hello", "start": 0.0, "end": 0.5, "speaker": "SPEAKER_00"},
            {"word": "world.", "start": 0.5, "end": 1.0, "speaker": "SPEAKER_00"},
            {"word": "How", "start": 2.5, "end": 3.0, "speaker": "SPEAKER_01"},
            {"word": "are", "start": 3.0, "end": 3.5, "speaker": "SPEAKER_01"},
            {"word": "you?", "start": 3.5, "end": 4.0, "speaker": "SPEAKER_01"},
        ],
    }
