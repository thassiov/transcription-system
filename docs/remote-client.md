# Remote Client

A containerized tool that runs on your local machine to batch-process videos for transcription.

## Overview

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         Your Machine (notebook/desktop)                      │
│                                                                              │
│  ~/Desktop/                                                                  │
│  ├── 2026-02-09 13-31-01.mkv                                                │
│  ├── 2026-02-10 10-59-54.mkv                                                │
│  ├── ...                                                                    │
│  └── (64 video files)                                                       │
│                                                                              │
│  ┌────────────────────────────────────────────────────────────────────────┐ │
│  │  Remote Client Container                                                │ │
│  │                                                                         │ │
│  │  Volume: /data ──► ~/Desktop                                            │ │
│  │  Volume: /registry ──► ~/.local/share/transcription/                    │ │
│  │                                                                         │ │
│  │  1. Scan /data for video/audio files                                    │ │
│  │  2. Check registry: what's new, pending, done?                          │ │
│  │  3. For each new file:                                                  │ │
│  │     - Extract audio (ffmpeg)                                            │ │
│  │     - Upload to broker                                                  │ │
│  │     - Save job_id to registry                                           │ │
│  │  4. Poll broker for completed jobs                                      │ │
│  │  5. Download results, organize output                                   │ │
│  │                                                                         │ │
│  └────────────────────────────────────────────────────────────────────────┘ │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
                                    │
                                    │ HTTPS (audio files ~50MB each)
                                    ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                              Broker (LXC)                                     │
│                                                                               │
│  POST /upload ──► Receive audio, enqueue job                                 │
│  GET /jobs/{id} ──► Job status                                               │
│  GET /files/{id}/result ──► Download transcription                           │
│                                                                               │
└──────────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
                              PostgreSQL
                              (job records persist)
```

## Usage

```bash
# Basic usage - point to a directory
docker run -v ~/Desktop:/data -v ~/.local/share/transcription:/registry \
  transcription-client

# With broker URL
docker run -v ~/Desktop:/data -v ~/.local/share/transcription:/registry \
  -e BROKER_URL=http://transcription.grid.local:8080 \
  transcription-client

# One-shot mode: submit all, exit immediately
docker run -v ~/Desktop:/data -v ~/.local/share/transcription:/registry \
  transcription-client --submit-only

# Sync mode: submit all, wait for completion, download results
docker run -v ~/Desktop:/data -v ~/.local/share/transcription:/registry \
  transcription-client --sync

# Daemon mode: watch for new files continuously
docker run -v ~/Desktop:/data -v ~/.local/share/transcription:/registry \
  transcription-client --watch
```

## Local Registry

The client maintains a local SQLite database to track state across runs:

```
~/.local/share/transcription/
├── registry.db          # SQLite database
└── cache/               # Extracted audio cache (optional)
    ├── abc123.wav
    └── def456.wav
```

### Registry Schema

```sql
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    
    -- Local file info
    local_path TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    file_size INTEGER,
    file_hash TEXT,                    -- SHA256 for deduplication
    
    -- Processing state
    status TEXT DEFAULT 'pending',     -- pending, extracting, uploading, processing, completed, failed
    
    -- Broker job tracking
    job_id TEXT,                       -- UUID from broker
    broker_url TEXT,                   -- Which broker handled this
    
    -- Audio extraction
    audio_path TEXT,                   -- Path to extracted audio
    audio_duration REAL,               -- Duration in seconds
    
    -- Timestamps
    discovered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    submitted_at TIMESTAMP,
    completed_at TIMESTAMP,
    
    -- Result info
    result_downloaded INTEGER DEFAULT 0,
    output_dir TEXT                    -- Where results were saved
);

CREATE INDEX idx_files_status ON files(status);
CREATE INDEX idx_files_job_id ON files(job_id);
CREATE INDEX idx_files_hash ON files(file_hash);
```

### File States

```
discovered ──► pending ──► extracting ──► uploading ──► processing ──► completed
                  │            │             │              │              │
                  └────────────┴─────────────┴──────────────┴──────────────┘
                                            │
                                            ▼
                                         failed
```

| Status | Description |
|--------|-------------|
| `pending` | File discovered, waiting to process |
| `extracting` | Extracting audio with ffmpeg |
| `uploading` | Uploading audio to broker |
| `processing` | Broker accepted, job in queue or running |
| `completed` | Transcription done, results downloaded |
| `failed` | Error occurred (see error field) |

---

## Output Structure

The remote client uses **in-place processing** by default - it creates output folders alongside your original files rather than moving them to separate directories.

> **Why?** Unlike server-side directory watching (which uses inbox → processing → completed transitions), the remote client operates on YOUR personal files. You don't want files suddenly moving to different folders. The SQLite registry tracks state instead of file location. See `entrypoints.md` for full rationale.

After processing, the directory looks like:

```
~/Desktop/
├── 2026-02-09 13-31-01/                    # Created for completed file
│   ├── 2026-02-09 13-31-01.mkv             # Original file (moved here)
│   ├── transcript.json                      # Full transcript with metadata
│   ├── transcript.srt                       # Subtitles
│   ├── transcript.txt                       # Plain text with timestamps
│   └── metadata.json                        # Processing metadata
│
├── 2026-02-10 10-59-54/
│   ├── 2026-02-10 10-59-54.mkv
│   ├── transcript.json
│   ├── transcript.srt
│   └── transcript.txt
│
├── 2026-02-11 12-01-23.mkv                  # Still pending
├── 2026-02-11 13-30-16.mkv                  # Still pending
└── ...
```

### metadata.json

```json
{
  "original_file": "2026-02-09 13-31-01.mkv",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "broker_url": "http://transcription.grid.local:8080",
  
  "source": {
    "file_size_bytes": 1572864000,
    "duration_seconds": 3600.5,
    "format": "mkv"
  },
  
  "processing": {
    "submitted_at": "2026-03-05T15:30:00Z",
    "completed_at": "2026-03-05T15:45:00Z",
    "processing_time_seconds": 325
  },
  
  "result": {
    "language": "en",
    "speakers": ["SPEAKER_00", "SPEAKER_01"],
    "word_count": 5432
  }
}
```

---

## Client Flow

### 1. Scan Phase

```python
def scan_directory(data_dir: Path) -> list[Path]:
    """Find all video/audio files in directory."""
    extensions = {'.mp4', '.mkv', '.webm', '.mov', '.avi', '.mp3', '.wav', '.m4a'}
    files = []
    
    for path in data_dir.iterdir():
        if path.is_file() and path.suffix.lower() in extensions:
            # Skip files already in output directories
            if not is_in_output_dir(path):
                files.append(path)
    
    return files
```

### 2. Registry Check

```python
def sync_registry(files: list[Path], registry: Registry) -> list[Path]:
    """Update registry with new files, return files needing processing."""
    to_process = []
    
    for path in files:
        record = registry.get_by_path(path)
        
        if record is None:
            # New file - add to registry
            registry.add(path, status='pending')
            to_process.append(path)
            
        elif record.status == 'pending':
            # Already known, still pending
            to_process.append(path)
            
        elif record.status == 'failed':
            # Retry failed files
            to_process.append(path)
            
        elif record.status == 'processing':
            # Check if job is actually done
            if check_job_status(record.job_id) == 'completed':
                to_process.append(path)  # Need to download results
                
        # completed files are skipped
    
    return to_process
```

### 3. Process Phase

```python
async def process_file(path: Path, registry: Registry, broker: BrokerClient):
    """Extract audio, upload, track job."""
    record = registry.get_by_path(path)
    
    # Extract audio
    registry.update(path, status='extracting')
    audio_path = await extract_audio(path)
    
    # Upload to broker
    registry.update(path, status='uploading', audio_path=audio_path)
    job_response = await broker.upload(audio_path, original_name=path.name)
    
    # Save job ID
    registry.update(
        path,
        status='processing',
        job_id=job_response['job_id'],
        submitted_at=datetime.now()
    )
```

### 4. Completion Phase

```python
async def check_and_download_results(registry: Registry, broker: BrokerClient):
    """Check processing jobs, download completed results."""
    
    processing = registry.get_by_status('processing')
    
    for record in processing:
        job = await broker.get_job(record.job_id)
        
        if job['status'] == 'successful':
            # Download results
            results = await broker.download_results(record.job_id)
            
            # Organize output
            output_dir = organize_output(record.local_path, results)
            
            # Update registry
            registry.update(
                record.local_path,
                status='completed',
                completed_at=datetime.now(),
                output_dir=output_dir
            )
            
        elif job['status'] in ('exception', 'canceled'):
            registry.update(
                record.local_path,
                status='failed',
                error=job.get('error')
            )
```

### 5. Organize Output

```python
def organize_output(original_path: Path, results: dict) -> Path:
    """Create output directory, move original, save transcripts."""
    
    # Create output directory (same name as file, without extension)
    output_dir = original_path.parent / original_path.stem
    output_dir.mkdir(exist_ok=True)
    
    # Move original file into directory
    new_original_path = output_dir / original_path.name
    original_path.rename(new_original_path)
    
    # Save transcript files
    for fmt, content in results['files'].items():
        output_path = output_dir / f"transcript.{fmt}"
        output_path.write_text(content)
    
    # Save metadata
    metadata_path = output_dir / "metadata.json"
    metadata_path.write_text(json.dumps(results['metadata'], indent=2))
    
    return output_dir
```

---

## Modes of Operation

### Submit Only (`--submit-only`)

```
1. Scan directory
2. Extract audio for new files
3. Upload to broker
4. Exit immediately

Use case: Submit before going to bed, results ready tomorrow
```

### Sync (`--sync`)

```
1. Scan directory
2. Extract and upload new files
3. Poll for all pending jobs
4. Download results as they complete
5. Exit when all done

Use case: Process a batch and wait for everything
```

### Watch (`--watch`)

```
1. Scan directory
2. Process existing files
3. Watch for new files (inotify/polling)
4. Process new files as they appear
5. Run until stopped

Use case: Continuous processing of incoming recordings
```

---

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
- Jobs are in PostgreSQL
- Results are stored in broker filesystem
- Client can fetch them when reconnected

---

## Broker API Requirements

The client needs these broker endpoints:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/upload` | POST | Upload audio, get job_id |
| `/jobs/{id}` | GET | Check job status |
| `/jobs/batch` | POST | Check multiple jobs at once |
| `/files/{id}/result` | GET | Download transcription files |
| `/health` | GET | Check broker availability |

### Batch Status Check

For efficiency with many jobs:

```http
POST /jobs/batch
Content-Type: application/json

{
  "job_ids": ["uuid-1", "uuid-2", "uuid-3", ...]
}

Response:
{
  "jobs": {
    "uuid-1": {"status": "successful", ...},
    "uuid-2": {"status": "picked", "progress": 45, ...},
    "uuid-3": {"status": "queued", ...}
  }
}
```

---

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `BROKER_URL` | `http://transcription.grid.local:8080` | Broker API URL |
| `DATA_DIR` | `/data` | Directory to scan for files |
| `REGISTRY_DIR` | `/registry` | Directory for registry database |
| `POLL_INTERVAL` | `30` | Seconds between status checks |
| `CONCURRENT_UPLOADS` | `2` | Max parallel uploads |
| `AUDIO_FORMAT` | `wav` | Output format for ffmpeg |
| `AUDIO_SAMPLE_RATE` | `16000` | Sample rate for extraction |

### Config File (optional)

```yaml
# /registry/config.yaml
broker:
  url: http://transcription.grid.local:8080
  timeout: 300

processing:
  concurrent_uploads: 2
  retry_failed: true
  retry_delay: 60

audio:
  format: wav
  sample_rate: 16000
  channels: 1

output:
  move_original: true
  formats:
    - json
    - srt
    - txt
```

---

## Docker Image

```dockerfile
FROM python:3.12-slim

# Install ffmpeg
RUN apt-get update && apt-get install -y ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Create mount points
VOLUME ["/data", "/registry"]

ENTRYPOINT ["python", "-m", "transcription_client"]
CMD ["--sync"]
```

### requirements.txt

```
httpx>=0.27.0
pydantic>=2.0.0
pydantic-settings>=2.0.0
rich>=13.0.0          # Nice CLI output
watchfiles>=0.21.0    # File watching
```

---

## CLI Output (using Rich)

```
$ docker run ... transcription-client --sync

╭─────────────────────────────────────────────────────────────────╮
│  Transcription Client                                           │
│  Broker: http://transcription.grid.local:8080 ✓                │
╰─────────────────────────────────────────────────────────────────╯

Scanning /data... found 64 video files

Registry status:
  • Pending:    34 files
  • Processing: 12 files
  • Completed:  18 files

Processing pending files...

  [1/34] 2026-02-11 12-01-23.mkv
         ├─ Extracting audio... done (45.2s, 52MB)
         ├─ Uploading... done (8.3s)
         └─ Job ID: 550e8400-e29b-41d4-a716-446655440000

  [2/34] 2026-02-11 13-30-16.mkv
         ├─ Extracting audio... ████████░░░░ 67%

Waiting for results...

  ┌──────────────────────────────┬──────────┬──────────┐
  │ File                         │ Status   │ Progress │
  ├──────────────────────────────┼──────────┼──────────┤
  │ 2026-02-09 13-31-01.mkv      │ complete │ ████████ │
  │ 2026-02-10 10-59-54.mkv      │ diarize  │ ██████░░ │
  │ 2026-02-10 14-24-22.mkv      │ transcr. │ ████░░░░ │
  │ 2026-02-11 12-01-23.mkv      │ queued   │ ░░░░░░░░ │
  └──────────────────────────────┴──────────┴──────────┘

Downloaded: 2026-02-09 13-31-01.mkv → ~/Desktop/2026-02-09 13-31-01/
```

---

## Summary

| Component | Responsibility |
|-----------|----------------|
| **Container** | Runs on your machine, accesses your files |
| **Registry (SQLite)** | Tracks file state across sessions |
| **ffmpeg** | Extracts audio locally (saves bandwidth) |
| **Broker API** | Receives audio, manages queue, stores results |
| **PostgreSQL** | Job persistence (survives disconnection) |

**Key features:**
- Runs anywhere with Docker
- Resume after disconnection
- No need to upload full videos
- Results organized alongside originals
- Works offline (queues locally, syncs when connected)
