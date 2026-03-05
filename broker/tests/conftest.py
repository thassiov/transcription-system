"""Pytest fixtures for broker tests."""

import tempfile
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from broker import __version__
from broker.config import Settings, configure
from broker.routes import (
    files_router,
    health_router,
    jobs_router,
    progress_router,
    upload_router,
)
from broker.services.file_processor import FileProcessor
from broker.services.job_service import JobService
from broker.services.storage import StorageService


def create_test_app() -> FastAPI:
    """Create a test app without database connection.

    This creates the app without the production lifespan that
    initializes the database pool.
    """

    @asynccontextmanager
    async def test_lifespan(app: FastAPI) -> AsyncIterator[None]:
        """No-op lifespan for tests."""
        yield

    app = FastAPI(
        title="Echo Broker (Test)",
        description="Test instance",
        version=__version__,
        lifespan=test_lifespan,
    )

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register routers
    app.include_router(upload_router)
    app.include_router(jobs_router)
    app.include_router(files_router)
    app.include_router(progress_router)
    app.include_router(health_router)

    return app


@pytest.fixture
def temp_storage_dir() -> Generator[Path, None, None]:
    """Create a temporary storage directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def test_settings(temp_storage_dir: Path) -> Settings:
    """Create test settings with temp storage."""
    # Set env var to avoid Pydantic type issues
    import os

    os.environ["ECHO_DATABASE_URL"] = "postgresql://echo:echo@localhost:5432/echo_test"

    settings = Settings(
        storage_dir=temp_storage_dir,
        log_format="console",
        log_level="DEBUG",
    )
    configure(settings)
    return settings


@pytest.fixture
def storage_service(test_settings: Settings) -> StorageService:
    """Create a storage service with test settings."""
    return StorageService(settings=test_settings)


@pytest.fixture
def mock_job_service() -> MagicMock:
    """Create a mock job service."""
    service = MagicMock(spec=JobService)
    # Make async methods return coroutines
    service.create_job = AsyncMock()
    service.get_job = AsyncMock()
    service.list_jobs = AsyncMock(return_value=([], 0))
    service.get_batch_status = AsyncMock(return_value={})
    service.cancel_job = AsyncMock()
    service.get_progress = AsyncMock()
    service.get_queue_stats = AsyncMock()
    return service


@pytest.fixture
def mock_file_processor() -> MagicMock:
    """Create a mock file processor."""
    processor = MagicMock(spec=FileProcessor)
    processor.is_allowed_extension = FileProcessor.is_allowed_extension
    processor.is_video = FileProcessor.is_video
    processor.is_audio = FileProcessor.is_audio
    processor.process = AsyncMock()
    return processor


@pytest.fixture
def mock_storage_service(temp_storage_dir: Path) -> MagicMock:
    """Create a mock storage service."""
    service = MagicMock(spec=StorageService)
    service.base_dir = temp_storage_dir
    service.check_quota = MagicMock(return_value=True)
    service.get_storage_usage = MagicMock(return_value=(0, 100 * 1024**3))
    service.compute_checksum = StorageService.compute_checksum
    service.file_exists = MagicMock(return_value=True)
    service.source_exists = MagicMock(return_value=True)
    service.output_exists = MagicMock(return_value=True)
    service.save_upload = AsyncMock()
    service.save_output = AsyncMock()
    service.read_output = AsyncMock(return_value='{"text": "test"}')
    service.get_source_path = MagicMock(return_value=temp_storage_dir / "source.wav")
    service.get_output_path = MagicMock(return_value=temp_storage_dir / "transcript.json")
    return service


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Create a test client for the API.

    Note: This doesn't initialize the database pool.
    Use mock services for unit tests.
    """
    app = create_test_app()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def sample_audio_content() -> bytes:
    """Create minimal WAV file content for testing."""
    # Minimal valid WAV header (44 bytes)
    # RIFF header
    riff = b"RIFF"
    file_size = (44 - 8).to_bytes(4, "little")  # File size minus 8
    wave = b"WAVE"

    # fmt subchunk
    fmt = b"fmt "
    fmt_size = (16).to_bytes(4, "little")  # 16 for PCM
    audio_format = (1).to_bytes(2, "little")  # 1 = PCM
    num_channels = (1).to_bytes(2, "little")
    sample_rate = (16000).to_bytes(4, "little")
    byte_rate = (32000).to_bytes(4, "little")
    block_align = (2).to_bytes(2, "little")
    bits_per_sample = (16).to_bytes(2, "little")

    # data subchunk
    data = b"data"
    data_size = (0).to_bytes(4, "little")

    return (
        riff
        + file_size
        + wave
        + fmt
        + fmt_size
        + audio_format
        + num_channels
        + sample_rate
        + byte_rate
        + block_align
        + bits_per_sample
        + data
        + data_size
    )
