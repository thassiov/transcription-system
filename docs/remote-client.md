# Remote Client

> Install note (2026-12-18): to run the client on a Linux workstation without Docker, as a systemd service, use `deploy/client/install.sh`. See [client-install.md](client-install.md).

A containerized tool that runs on your local machine to batch-process video and audio files for transcription.

## Overview

```
                            Your Machine (notebook/desktop)

  ~/Desktop/
  +-- 2026-02-09 13-31-01.mkv
  +-- 2026-02-10 10-59-54.mkv
  +-- meeting-recording.wav
  +-- ...

  +-----------------------------------------------------------------------+
  |  Echo Client Container                                                |
  |                                                                       |
  |  Volume: /data --> ~/Desktop                                          |
  |  Volume: /registry --> ~/.local/share/echo/                           |
  |                                                                       |
  |  1. Scan /data for video/audio files                                  |
  |  2. Check registry: what's new, pending, done?                        |
  |  3. For each new file:                                                |
  |     - Check if audio is already in target format (WAV 16kHz mono)     |
  |     - If yes: copy directly (passthrough mode)                        |
  |     - If no: extract/convert audio with ffmpeg                        |
  |     - Upload to broker                                                |
  |     - Save job_id to registry                                         |
  |  4. Poll broker for completed jobs                                    |
  |  5. Download results, organize output                                 |
  |                                                                       |
  +-----------------------------------------------------------------------+
                                    |
                                    | HTTPS (audio files ~50MB each)
                                    v
  +-----------------------------------------------------------------------+
  |                              Broker                                   |
  |                                                                       |
  |  POST /upload --> Receive audio, enqueue job                          |
  |  GET /jobs/{id} --> Job status                                        |
  |  POST /jobs/batch --> Batch status check                              |
  |  GET /files/{id}/result --> Download transcription                    |
  |                                                                       |
  +-----------------------------------------------------------------------+
                                    |
                                    v
                              PostgreSQL
                              (job records persist)
```

## Quick Start

```bash
# Build from repo root
docker build -t echo-client -f client/Dockerfile .

# Basic usage - point to a directory
docker run --rm \
  -v ~/Desktop:/data \
  -v ~/.local/share/echo:/registry \
  -e ECHO_CLIENT_BROKER_URL=http://broker.echo.grid.local:8080 \
  echo-client --sync

# One-shot mode: submit all, exit immediately  
docker run --rm \
  -v ~/Desktop:/data \
  -v ~/.local/share/echo:/registry \
  -e ECHO_CLIENT_BROKER_URL=http://broker.echo.grid.local:8080 \
  echo-client --submit-only

# Watch mode: continuously monitor for new files
docker run --rm \
  -v ~/Desktop:/data \
  -v ~/.local/share/echo:/registry \
  -e ECHO_CLIENT_BROKER_URL=http://broker.echo.grid.local:8080 \
  echo-client --watch
```

## Supported File Types

### Video Files
- `.mp4`, `.mkv`, `.webm`, `.mov`, `.avi`
- Audio is extracted using ffmpeg before upload

### Audio Files  
- `.mp3`, `.wav`, `.flac`, `.m4a`, `.ogg`
- Converted to WAV 16kHz mono (unless already in that format)

### Passthrough Mode

When the client encounters an audio file that's already in the target format (WAV, 16kHz sample rate, mono channel), it skips the ffmpeg conversion and copies the file directly. This avoids unnecessary re-encoding and saves processing time.

The broker also supports passthrough - if it receives a file already in target format, it stores it directly without conversion.

```
Audio file already WAV 16kHz mono?
  YES --> Copy directly (passthrough)
  NO  --> Convert with ffmpeg --> WAV 16kHz mono
```

## Local Registry

The client maintains a SQLite database to track file state across runs:

```
~/.local/share/echo/
+-- registry.db          # SQLite database
```

### Registry Schema

```sql
CREATE TABLE files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    
    -- Local file info
    local_path TEXT UNIQUE NOT NULL,
    file_size INTEGER,
    file_hash TEXT,                    -- SHA256 for deduplication
    
    -- Processing state
    status TEXT DEFAULT 'pending',     -- pending, extracting, uploading, 
                                       -- processing, completed, failed
    error TEXT,                        -- Error message if failed
    
    -- Broker job tracking  
    job_id INTEGER,                    -- PGQueuer job ID from broker
    file_id TEXT,                      -- UUID for file downloads
    broker_url TEXT,                   -- Which broker handled this
    
    -- Audio extraction
    audio_path TEXT,                   -- Path to extracted audio (temp)
    audio_duration REAL,               -- Duration in seconds
    
    -- Timestamps
    discovered_at TEXT,
    submitted_at TEXT,
    completed_at TEXT,
    
    -- Result info
    result_downloaded INTEGER DEFAULT 0,
    output_dir TEXT                    -- Where results were saved
);
```

### File States

```
pending --> extracting --> uploading --> processing --> completed
    |           |             |              |
    +-----------+-------------+--------------+--------> failed
```

| Status | Description |
|--------|-------------|
| `pending` | File discovered, waiting to process |
| `extracting` | Extracting/converting audio with ffmpeg |
| `uploading` | Uploading audio to broker |
| `processing` | Broker accepted, job in queue or running |
| `completed` | Transcription done, results downloaded |
| `failed` | Error occurred (see error field) |

## Output Structure

After processing, the client creates an output directory alongside each original file:

```
~/Desktop/
+-- 2026-02-09 13-31-01/                    # Created for completed file
|   +-- 2026-02-09 13-31-01.mkv             # Original (moved here if configured)
|   +-- transcript.json                      # Full transcript with metadata
|   +-- transcript.srt                       # Subtitles
|   +-- transcript.txt                       # Plain text with timestamps
|   +-- metadata.json                        # Processing metadata
|
+-- 2026-02-10 10-59-54/
|   +-- 2026-02-10 10-59-54.mkv
|   +-- transcript.json
|   +-- transcript.srt
|   +-- transcript.txt
|   +-- metadata.json
|
+-- 2026-02-11 12-01-23.mkv                  # Still pending
+-- 2026-02-11 13-30-16.mkv                  # Still pending
```

### metadata.json

```json
{
  "original_file": "2026-02-09 13-31-01.mkv",
  "job_id": 42,
  "file_id": "550e8400-e29b-41d4-a716-446655440000",
  "broker_url": "http://broker.echo.grid.local:8080",
  
  "source": {
    "file_size_bytes": 1572864000,
    "duration_seconds": 3600.5
  },
  
  "processing": {
    "submitted_at": "2026-03-05T15:30:00Z",
    "completed_at": "2026-03-05T15:45:00Z"
  },
  
  "result": {
    "language": "en",
    "speakers": ["SPEAKER_00", "SPEAKER_01"],
    "word_count": 5432
  }
}
```

## Modes of Operation

### Submit Only (`--submit-only`)

```
1. Scan directory for video/audio files
2. Extract/convert audio for new files
3. Upload to broker
4. Exit immediately (don't wait for results)

Use case: Submit before going to bed, results ready tomorrow
```

### Sync (`--sync`) - Default

```
1. Scan directory for video/audio files
2. Extract and upload new files
3. Poll for all pending jobs every 30 seconds
4. Download results as they complete
5. Exit when all done

Use case: Process a batch and wait for everything
```

### Watch (`--watch`)

```
1. Scan directory for video/audio files
2. Process existing files
3. Continue scanning at regular intervals
4. Process new files as they appear
5. Run until stopped (Ctrl+C)

Use case: Continuous processing of incoming recordings
```

## Configuration

All settings use the `ECHO_CLIENT_` environment variable prefix.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ECHO_CLIENT_BROKER_URL` | `http://broker.echo.grid.local:8080` | Broker API URL |
| `ECHO_CLIENT_BROKER_TIMEOUT` | `300` | HTTP timeout in seconds |
| `ECHO_CLIENT_DATA_DIR` | `/data` | Directory to scan for files |
| `ECHO_CLIENT_REGISTRY_DIR` | `/registry` | Directory for registry database |
| `ECHO_CLIENT_POLL_INTERVAL` | `30` | Seconds between status checks |
| `ECHO_CLIENT_CONCURRENT_UPLOADS` | `2` | Max parallel uploads (1-10) |
| `ECHO_CLIENT_MOVE_ORIGINAL` | `true` | Move original file into output directory |
| `ECHO_CLIENT_OUTPUT_FORMATS` | `json,srt,txt` | Output formats to download |
| `ECHO_CLIENT_LOG_LEVEL` | `INFO` | Log level (DEBUG, INFO, WARNING, ERROR) |

### Audio Extraction Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `ECHO_CLIENT_FFMPEG_PATH` | `ffmpeg` | Path to ffmpeg binary |
| `ECHO_CLIENT_FFPROBE_PATH` | `ffprobe` | Path to ffprobe binary |
| `ECHO_CLIENT_AUDIO_FORMAT` | `wav` | Output format (`wav` or `flac`) |
| `ECHO_CLIENT_AUDIO_SAMPLE_RATE` | `16000` | Sample rate in Hz |
| `ECHO_CLIENT_AUDIO_CHANNELS` | `1` | Number of channels (mono) |

### CLI Arguments

```bash
echo-client [OPTIONS]

Options:
  --version              Show version and exit
  --submit-only          Submit files and exit immediately
  --sync                 Submit files and wait for results (default)
  --watch                Watch for new files continuously
  --broker-url URL       Override broker URL
  --data-dir PATH        Override data directory
  --registry-dir PATH    Override registry directory  
  --poll-interval SECS   Override poll interval
  --log-level LEVEL      Set log level (DEBUG, INFO, WARNING, ERROR)
  --json-logs            Output logs in JSON format
```

## Reconnection & Resume

The registry enables seamless resume after disconnection:

```
Session 1:
  - Discover 64 files
  - Submit 30 files
  - Connection lost / container stopped

Session 2:
  - Load registry
  - 30 files show status='processing' with job_id
  - 34 files show status='pending'
  - Check broker for completed jobs in batch
  - Download results for completed
  - Continue submitting pending
```

Even if broker was offline:
- Jobs are persisted in PostgreSQL
- Results are stored in broker filesystem  
- Client can fetch them when reconnected

## Broker API Endpoints

The client uses these broker endpoints:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/health` | GET | Check broker availability |
| `/upload` | POST | Upload audio, get job_id and file_id |
| `/jobs/{id}` | GET | Check single job status |
| `/jobs/batch` | POST | Check multiple jobs at once |
| `/files/{id}/result?format=X` | GET | Download transcription in format |

### Batch Status Check

For efficiency when tracking many jobs:

```http
POST /jobs/batch
Content-Type: application/json

{
  "job_ids": [1, 2, 3, 42, 99]
}

Response:
{
  "jobs": {
    "1": {"status": "successful", "stage": "complete", "percent": 100},
    "2": {"status": "picked", "stage": "transcribing", "percent": 45},
    "3": {"status": "queued", "stage": "queued", "percent": 0}
  }
}
```

## Docker Image

### Dockerfile

```dockerfile
# Build from repo root:
#   docker build -t echo-client -f client/Dockerfile .

FROM python:3.12-slim

# Install ffmpeg
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY client/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy shared audio module (lightweight, no sqlalchemy deps)
COPY shared/__init__.py /app/shared/__init__.py
COPY shared/audio.py /app/shared/audio.py

# Copy application as a package
COPY client/ /app/client/

# Add app to Python path
ENV PYTHONPATH=/app

# Create mount points
VOLUME ["/data", "/registry"]

# Set environment defaults
ENV ECHO_CLIENT_DATA_DIR=/data
ENV ECHO_CLIENT_REGISTRY_DIR=/registry
ENV ECHO_CLIENT_LOG_LEVEL=INFO

ENTRYPOINT ["python", "-m", "client"]
CMD ["--sync"]
```

### Dependencies (requirements.txt)

```
httpx>=0.27.0
pydantic>=2.0.0
pydantic-settings>=2.0.0
structlog>=24.0.0
```

## Architecture

### Component Responsibilities

| Component | Responsibility |
|-----------|----------------|
| **Container** | Runs on your machine, accesses your files via volumes |
| **Scanner** | Finds video/audio files, skips output directories |
| **Registry (SQLite)** | Tracks file state across sessions |
| **Extractor** | Extracts audio using ffmpeg (or passthrough for WAV 16kHz mono) |
| **Broker Client** | HTTP client for broker API |
| **Organizer** | Creates output directories, saves transcripts |

### Processing Flow

```
1. SCAN
   +-- Find all video/audio files in /data
   +-- Skip files inside output directories
   +-- Skip files already completed in registry

2. SYNC REGISTRY  
   +-- Add new files as 'pending'
   +-- Identify files needing retry (failed)
   +-- Identify files needing result download (processing)

3. PROCESS EACH FILE
   +-- Check if already WAV 16kHz mono (passthrough?)
   +-- Extract/convert audio with ffmpeg if needed
   +-- Upload to broker
   +-- Store job_id and file_id in registry
   +-- Clean up temporary audio file

4. POLL FOR RESULTS
   +-- Batch check all 'processing' jobs
   +-- Download results for completed jobs
   +-- Organize output (create directory, save transcripts)
   +-- Update registry status

5. REPEAT (watch mode) or EXIT (sync/submit-only mode)
```

### Shared Code

The client uses `shared/audio.py` for audio format detection:

```python
from shared.audio import (
    TARGET_FORMAT,      # "wav"
    TARGET_SAMPLE_RATE, # 16000
    TARGET_CHANNELS,    # 1
    check_target_format,
    copy_audio_file,
)

# Check if file needs conversion
is_target, metadata = await check_target_format(audio_path, "ffprobe")

if is_target:
    # Passthrough: copy without conversion
    copy_audio_file(audio_path, output_path)
else:
    # Convert with ffmpeg
    await extract_audio(audio_path, output_path)
```

This same module is used by the broker, ensuring consistent format detection.

## Troubleshooting

### Common Issues

**"broker_unreachable" error**
- Check that `ECHO_CLIENT_BROKER_URL` is correct
- Verify network connectivity to broker
- Check if broker is running: `curl http://broker:8080/health`

**Files not being detected**
- Check file extensions are supported (.mp4, .mkv, .wav, etc.)
- Check files aren't inside output directories (folders with transcripts)
- Check registry: files may already be marked completed

**"extraction_failed" error**
- Ensure ffmpeg is installed in container
- Check file isn't corrupted
- Check disk space for temporary audio files

**Jobs stuck in "processing"**
- Check broker and worker are running
- Check PostgreSQL connectivity
- Jobs may be queued waiting for worker capacity

### Viewing Registry State

```bash
# Enter running container
docker exec -it <container_id> sh

# Query registry
sqlite3 /registry/registry.db "SELECT local_path, status, job_id FROM files"

# Count by status
sqlite3 /registry/registry.db "SELECT status, COUNT(*) FROM files GROUP BY status"

# View failed files
sqlite3 /registry/registry.db "SELECT local_path, error FROM files WHERE status='failed'"
```

### Resetting a Failed File

```bash
# Mark file as pending to retry
sqlite3 /registry/registry.db "UPDATE files SET status='pending', error=NULL WHERE local_path='/data/myfile.mkv'"
```
