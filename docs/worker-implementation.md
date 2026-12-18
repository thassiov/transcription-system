# Worker Implementation

> Naming note (2026-12-18): the machine called `gaming-pc` in this document is now `windows-pc` (10.0.0.50). Echo is deployed by CI; see [deployment.md](deployment.md).

The worker is a PGQueuer consumer that pulls transcription jobs from the queue, processes them with Speaches, and uploads results to the broker.

## Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                       Worker (gaming-pc)                         │
│                                                                  │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │                     PGQueuer Worker                         │ │
│  │                                                             │ │
│  │  pgq run worker:main --max-concurrent-tasks 1              │ │
│  │                                                             │ │
│  │  Connects to: postgres.grid.local                          │ │
│  │  Listens for: NOTIFY on pgqueuer channel                   │ │
│  │  Claims jobs: FOR UPDATE SKIP LOCKED                       │ │
│  │                                                             │ │
│  └───────────────────────┬─────────────────────────────────────┘ │
│                          │                                       │
│                          ▼                                       │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │               Transcription Entrypoint                      │ │
│  │                                                             │ │
│  │  @pgq.entrypoint("transcribe", serialized_dispatch=True)   │ │
│  │                                                             │ │
│  │  1. Parse job payload (file_id, options)                   │ │
│  │  2. Download source audio from broker                       │ │
│  │  3. Transcribe with Speaches                                │ │
│  │  4. Diarize with Speaches (if enabled)                      │ │
│  │  5. Generate output formats (SRT, TXT, etc.)                │ │
│  │  6. Upload results to broker                                │ │
│  │  7. Return (PGQueuer marks job successful)                  │ │
│  │                                                             │ │
│  └───────────────────────┬─────────────────────────────────────┘ │
│                          │                                       │
│                          ▼                                       │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │                    Speaches (localhost:8000)                │ │
│  │                                                             │ │
│  │  /v1/audio/transcriptions  - Whisper transcription          │ │
│  │  /v1/audio/speech-to-text  - Diarization                    │ │
│  │                                                             │ │
│  └────────────────────────────────────────────────────────────┘ │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

---

## Project Structure

```
worker/
├── main.py                 # PGQueuer worker entry point
├── transcribe.py           # Transcription entrypoint logic
├── speaches_client.py      # Speaches API client
├── broker_client.py        # Broker API client (download/upload)
├── formatters.py           # Output format generators (SRT, TXT, etc.)
├── config.py               # Configuration
├── requirements.txt        # Python dependencies
├── Dockerfile              # Worker container image
└── docker-compose.yml      # Worker + Speaches stack
```

---

## Entry Point: main.py

```python
"""PGQueuer worker entry point."""

import asyncio
import asyncpg
from pgqueuer import PgQueuer
from pgqueuer.db import AsyncpgDriver

from config import settings
from transcribe import register_entrypoints


async def main() -> PgQueuer:
    """Create and configure the PGQueuer worker."""
    
    # Connect to PostgreSQL
    conn = await asyncpg.connect(settings.database_url)
    driver = AsyncpgDriver(conn)
    
    # Shared resources available to all jobs
    resources = {
        "broker_url": settings.broker_url,
        "speaches_url": settings.speaches_url,
        "temp_dir": settings.temp_dir,
    }
    
    # Create PGQueuer instance
    pgq = PgQueuer(driver, resources=resources)
    
    # Register entrypoints
    register_entrypoints(pgq)
    
    return pgq


if __name__ == "__main__":
    # For local testing; normally run via `pgq run worker.main:main`
    asyncio.run(main())
```

---

## Transcription Entrypoint: transcribe.py

```python
"""Transcription job entrypoint."""

import json
import tempfile
from pathlib import Path

from pgqueuer import PgQueuer
from pgqueuer.models import Job, Context

from broker_client import BrokerClient
from speaches_client import SpeachesClient
from formatters import generate_srt, generate_txt, generate_vtt


def register_entrypoints(pgq: PgQueuer) -> None:
    """Register all job entrypoints."""
    
    @pgq.entrypoint("transcribe", serialized_dispatch=True, accepts_context=True)
    async def transcribe(job: Job, ctx: Context) -> None:
        """
        Process a transcription job.
        
        1. Download source audio from broker
        2. Transcribe with Speaches
        3. Diarize if requested
        4. Generate output formats
        5. Upload results to broker
        """
        # Parse job payload
        payload = json.loads(job.payload.decode())
        file_id = payload["file_id"]
        options = {
            "language": payload.get("language", "auto"),
            "diarize": payload.get("diarize", True),
            "output_formats": payload.get("output_formats", ["json", "srt", "txt"]),
        }
        
        # Get shared resources
        broker_url = ctx.resources["broker_url"]
        speaches_url = ctx.resources["speaches_url"]
        temp_dir = Path(ctx.resources["temp_dir"])
        
        # Initialize clients
        broker = BrokerClient(broker_url)
        speaches = SpeachesClient(speaches_url)
        
        # Create temp directory for this job
        job_temp = temp_dir / str(job.id)
        job_temp.mkdir(parents=True, exist_ok=True)
        
        try:
            # 1. Download source audio from broker
            audio_path = job_temp / "source.wav"
            await broker.download_source(file_id, audio_path)
            
            # 2. Transcribe with Speaches
            transcript = await speaches.transcribe(
                audio_path,
                language=options["language"],
            )
            
            # 3. Diarize if requested
            if options["diarize"]:
                transcript = await speaches.diarize(
                    audio_path,
                    transcript,
                )
            
            # 4. Generate output formats
            outputs = {"json": transcript}
            
            if "srt" in options["output_formats"]:
                outputs["srt"] = generate_srt(transcript)
            
            if "txt" in options["output_formats"]:
                outputs["txt"] = generate_txt(transcript)
            
            if "vtt" in options["output_formats"]:
                outputs["vtt"] = generate_vtt(transcript)
            
            # 5. Upload results to broker
            await broker.upload_result(file_id, outputs)
            
            # Job completes successfully when this function returns
            
        finally:
            # Cleanup temp files
            import shutil
            shutil.rmtree(job_temp, ignore_errors=True)
```

---

## Broker Client: broker_client.py

```python
"""HTTP client for broker API."""

import json
from pathlib import Path
from typing import Any

import httpx


class BrokerClient:
    """Client for broker file operations."""
    
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=300)  # 5 min timeout for downloads
    
    async def download_source(self, file_id: str, dest_path: Path) -> None:
        """
        Download source audio file from broker.
        
        This downloads the extracted WAV audio, not the original video.
        """
        url = f"{self.base_url}/files/{file_id}/source"
        
        async with self.client.stream("GET", url) as response:
            response.raise_for_status()
            
            with open(dest_path, "wb") as f:
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    f.write(chunk)
    
    async def upload_result(self, file_id: str, outputs: dict[str, Any]) -> None:
        """
        Upload transcription results to broker.
        
        Args:
            file_id: Job/file ID
            outputs: Dict of format -> content
                     {"json": dict, "srt": str, "txt": str, ...}
        """
        url = f"{self.base_url}/files/{file_id}/result"
        
        # Prepare multipart form data
        files = {}
        
        # JSON result is required
        files["result"] = (
            "result.json",
            json.dumps(outputs["json"]),
            "application/json",
        )
        
        # Add other formats
        for fmt, content in outputs.items():
            if fmt == "json":
                continue
            
            files[fmt] = (
                f"transcript.{fmt}",
                content if isinstance(content, str) else json.dumps(content),
                "text/plain",
            )
        
        response = await self.client.post(url, files=files)
        response.raise_for_status()
    
    async def close(self):
        """Close the HTTP client."""
        await self.client.aclose()
```

---

## Speaches Client: speaches_client.py

```python
"""HTTP client for Speaches API."""

import json
from pathlib import Path
from typing import Any

import httpx


class SpeachesClient:
    """Client for Speaches transcription service."""
    
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=3600)  # 1 hour timeout
    
    async def transcribe(
        self,
        audio_path: Path,
        language: str = "auto",
    ) -> dict[str, Any]:
        """
        Transcribe audio file.
        
        Args:
            audio_path: Path to audio file (WAV)
            language: Language code or "auto"
        
        Returns:
            Transcription result with segments and words
        """
        url = f"{self.base_url}/v1/audio/transcriptions"
        
        with open(audio_path, "rb") as f:
            files = {"file": (audio_path.name, f, "audio/wav")}
            data = {
                "response_format": "verbose_json",
                "timestamp_granularities": ["word", "segment"],
            }
            
            if language != "auto":
                data["language"] = language
            
            response = await self.client.post(url, files=files, data=data)
            response.raise_for_status()
            
            return response.json()
    
    async def diarize(
        self,
        audio_path: Path,
        transcript: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Add speaker diarization to transcript.
        
        Args:
            audio_path: Path to audio file
            transcript: Existing transcription result
        
        Returns:
            Transcript with speaker labels added
        """
        url = f"{self.base_url}/v1/audio/speech-to-text"
        
        with open(audio_path, "rb") as f:
            files = {"file": (audio_path.name, f, "audio/wav")}
            data = {
                "diarize": "true",
                "response_format": "verbose_json",
            }
            
            response = await self.client.post(url, files=files, data=data)
            response.raise_for_status()
            
            diarized = response.json()
        
        # Merge diarization info into original transcript
        return self._merge_diarization(transcript, diarized)
    
    def _merge_diarization(
        self,
        transcript: dict[str, Any],
        diarized: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge speaker labels from diarization into transcript."""
        # Get speaker map from diarized result
        speaker_segments = []
        for seg in diarized.get("segments", []):
            if "speaker" in seg:
                speaker_segments.append({
                    "start": seg["start"],
                    "end": seg["end"],
                    "speaker": seg["speaker"],
                })
        
        # Assign speakers to transcript segments
        for seg in transcript.get("segments", []):
            seg_mid = (seg["start"] + seg["end"]) / 2
            
            # Find matching speaker segment
            for sp in speaker_segments:
                if sp["start"] <= seg_mid <= sp["end"]:
                    seg["speaker"] = sp["speaker"]
                    break
            else:
                seg["speaker"] = "SPEAKER_UNKNOWN"
        
        # Add speaker list to transcript
        speakers = set(s.get("speaker") for s in transcript.get("segments", []))
        transcript["speakers"] = sorted(speakers)
        
        return transcript
    
    async def close(self):
        """Close the HTTP client."""
        await self.client.aclose()
```

---

## Output Formatters: formatters.py

```python
"""Generate output formats from transcript."""

from typing import Any


def generate_srt(transcript: dict[str, Any]) -> str:
    """Generate SRT subtitle format."""
    lines = []
    
    for i, seg in enumerate(transcript.get("segments", []), 1):
        start = _format_timestamp_srt(seg["start"])
        end = _format_timestamp_srt(seg["end"])
        text = seg.get("text", "").strip()
        speaker = seg.get("speaker", "")
        
        if speaker:
            text = f"[{speaker}] {text}"
        
        lines.append(f"{i}")
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")
    
    return "\n".join(lines)


def generate_vtt(transcript: dict[str, Any]) -> str:
    """Generate WebVTT subtitle format."""
    lines = ["WEBVTT", ""]
    
    for seg in transcript.get("segments", []):
        start = _format_timestamp_vtt(seg["start"])
        end = _format_timestamp_vtt(seg["end"])
        text = seg.get("text", "").strip()
        speaker = seg.get("speaker", "")
        
        if speaker:
            text = f"<v {speaker}>{text}"
        
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")
    
    return "\n".join(lines)


def generate_txt(transcript: dict[str, Any]) -> str:
    """Generate plain text format with timestamps and speakers."""
    lines = []
    
    for seg in transcript.get("segments", []):
        timestamp = _format_timestamp_txt(seg["start"])
        text = seg.get("text", "").strip()
        speaker = seg.get("speaker", "")
        
        if speaker:
            lines.append(f"[{timestamp}] {speaker}: {text}")
        else:
            lines.append(f"[{timestamp}] {text}")
    
    return "\n".join(lines)


def _format_timestamp_srt(seconds: float) -> str:
    """Format timestamp for SRT (HH:MM:SS,mmm)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _format_timestamp_vtt(seconds: float) -> str:
    """Format timestamp for VTT (HH:MM:SS.mmm)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _format_timestamp_txt(seconds: float) -> str:
    """Format timestamp for plain text (HH:MM:SS)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
```

---

## Configuration: config.py

```python
"""Worker configuration."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Worker settings from environment variables."""
    
    # PostgreSQL connection
    database_url: str = "postgresql://transcription:password@postgres.grid.local:5432/transcription"
    
    # Broker URL
    broker_url: str = "http://broker.echo.grid.local:8080"
    
    # Speaches URL (local to worker container)
    speaches_url: str = "http://localhost:8000"
    
    # Temporary directory for processing
    temp_dir: str = "/tmp/transcription"
    
    class Config:
        env_prefix = "WORKER_"


settings = Settings()
```

---

## Docker Compose: docker-compose.yml

```yaml
version: "3.8"

services:
  worker:
    build: .
    command: pgq run worker.main:main --max-concurrent-tasks 1
    environment:
      - WORKER_DATABASE_URL=postgresql://transcription:${DB_PASSWORD}@postgres.grid.local:5432/transcription
      - WORKER_BROKER_URL=http://broker.echo.grid.local:8080
      - WORKER_SPEACHES_URL=http://speaches:8000
      - WORKER_TEMP_DIR=/tmp/transcription
    volumes:
      - worker-temp:/tmp/transcription
    depends_on:
      - speaches
    restart: unless-stopped

  speaches:
    image: ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1
    ports:
      - "8000:8000"
    environment:
      - WHISPER__MODEL=large-v3
      - DEVICE=cuda
    volumes:
      - speaches-models:/root/.cache
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
    restart: unless-stopped

volumes:
  worker-temp:
  speaches-models:
```

---

## Dockerfile

```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create temp directory
RUN mkdir -p /tmp/transcription

# Run as non-root user
RUN useradd -m worker
USER worker

# Entry point is set in docker-compose (pgq run)
CMD ["python", "-m", "worker.main"]
```

---

## Requirements: requirements.txt

```
pgqueuer[asyncpg]>=0.26.0
httpx>=0.27.0
pydantic-settings>=2.0.0
```

---

## Running the Worker

### Development

```bash
# Set environment variables
export WORKER_DATABASE_URL="postgresql://transcription:pass@postgres.grid.local:5432/transcription"
export WORKER_BROKER_URL="http://localhost:8080"
export WORKER_SPEACHES_URL="http://localhost:8000"

# Run with PGQueuer CLI
pgq run worker.main:main --max-concurrent-tasks 1
```

### Production (Docker Compose)

```bash
cd worker
echo "DB_PASSWORD=your-password" > .env
docker compose up -d
```

---

## Job Cancellation Support

To support job cancellation (user clicks "Cancel" in dashboard):

```python
@pgq.entrypoint("transcribe", serialized_dispatch=True, accepts_context=True)
async def transcribe(job: Job, ctx: Context) -> None:
    # ... setup code ...
    
    # Check cancellation at stage boundaries
    cancel_scope = ctx.cancellation
    
    # Download
    if cancel_scope.cancel_called:
        return
    await broker.download_source(file_id, audio_path)
    
    # Transcribe
    if cancel_scope.cancel_called:
        return
    transcript = await speaches.transcribe(audio_path)
    
    # Diarize
    if cancel_scope.cancel_called:
        return
    if options["diarize"]:
        transcript = await speaches.diarize(audio_path, transcript)
    
    # Upload (always try to upload partial results?)
    await broker.upload_result(file_id, outputs)
```

---

## Error Handling

```python
@pgq.entrypoint("transcribe", serialized_dispatch=True, accepts_context=True)
async def transcribe(job: Job, ctx: Context) -> None:
    try:
        # ... processing code ...
        pass
    
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            # File not found on broker - permanent failure
            raise ValueError(f"Source file not found: {file_id}")
        else:
            # Temporary error - will be retried
            raise
    
    except Exception as e:
        # Log error details
        logger.exception(f"Job {job.id} failed: {e}")
        raise  # PGQueuer will mark as failed
```

For automatic retries with backoff:

```python
from pgqueuer.executors import RetryWithBackoffEntrypointExecutor

@pgq.entrypoint(
    "transcribe",
    serialized_dispatch=True,
    accepts_context=True,
    executor_factory=lambda p: RetryWithBackoffEntrypointExecutor(
        parameters=p,
        max_attempts=3,
        max_delay=timedelta(minutes=5),
        max_time=timedelta(hours=2),
    ),
)
async def transcribe(job: Job, ctx: Context) -> None:
    # Will automatically retry on failure with exponential backoff
    pass
```
