# Echo Transcription System - Architecture

## Overview

Echo is a distributed audio transcription system with speaker diarization. It consists of four main components:

```
┌─────────┐     ┌─────────┐     ┌──────────┐     ┌──────────┐
│  Client │────▶│  Broker │────▶│ PostgreSQL│────▶│  Worker  │
└─────────┘     └─────────┘     └──────────┘     └──────────┘
                                                       │
                                                       ▼
                                                 ┌──────────┐
                                                 │ Speaches │
                                                 └──────────┘
```

| Component | Purpose | Technology |
|-----------|---------|------------|
| **Broker** | REST API, file storage, job management | FastAPI, asyncpg |
| **PostgreSQL** | Job queue, metadata, progress tracking | PostgreSQL + pgqueuer |
| **Worker** | Job processing, transcription orchestration | Python, pgqueuer |
| **Speaches** | Speech-to-text, speaker diarization | faster-whisper, pyannote |

---

## Component Details

### Broker

The broker is the API gateway and file storage layer.

**Responsibilities:**
- Accept file uploads via REST API
- Store audio files on disk
- Create jobs in the queue
- Track job progress via PostgreSQL LISTEN/NOTIFY
- Serve transcription results

**Key Endpoints:**
| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/upload` | POST | Upload audio file, create job |
| `/jobs/{id}` | GET | Get job status and details |
| `/jobs/batch` | POST | Get status for multiple jobs |
| `/files/{file_id}/source` | GET | Download source audio |
| `/files/{file_id}/result` | GET | Download transcription result |
| `/health` | GET | Health check |
| `/metrics` | GET | Prometheus metrics |

**Progress Listener:**
The broker runs a `ProgressListener` that:
1. Opens a dedicated PostgreSQL connection
2. Executes `LISTEN job_progress`
3. When NOTIFY arrives, updates the `job_progress` table
4. Uses `asyncio.Lock` to serialize concurrent writes (required by asyncpg)

### PostgreSQL

PostgreSQL serves as both the job queue (via pgqueuer) and the data store.

**Tables:**
| Table | Purpose |
|-------|---------|
| `pgqueuer` | Active job queue (jobs waiting or in progress) |
| `pgqueuer_log` | Completed/failed jobs (moved here after completion) |
| `files` | File metadata (original name, duration, size, checksum) |
| `job_metadata` | Job settings and results (language, diarize, output formats) |
| `job_progress` | Current progress state (stage, percent, message) |
| `job_results` | Full transcription JSON |

**Job Lifecycle in Database:**
```
1. Job created    → INSERT into pgqueuer (status: queued)
2. Worker picks   → UPDATE pgqueuer (status: picked)
3. Job completes  → DELETE from pgqueuer, INSERT into pgqueuer_log
4. Results saved  → INSERT into job_results
```

### Worker

The worker processes transcription jobs.

**Responsibilities:**
- Poll PostgreSQL for queued jobs (via pgqueuer)
- Download source audio from broker
- Orchestrate transcription and diarization via Speaches
- Generate output formats (JSON, SRT, TXT)
- Upload results back to broker
- Report progress via PostgreSQL NOTIFY

**Configuration (Environment Variables):**
| Variable | Purpose | Example |
|----------|---------|---------|
| `ECHO_WORKER_DATABASE_URL` | PostgreSQL connection | `postgresql://echo:echo@localhost:5432/echo` |
| `ECHO_WORKER_BROKER_URL` | Broker API URL | `http://localhost:8080` |
| `ECHO_WORKER_SPEACHES_URL` | Speaches API URL | `http://localhost:8000` |
| `ECHO_WORKER_LOG_LEVEL` | Log verbosity | `INFO` or `DEBUG` |

### Speaches

Speaches is the ML inference server for speech processing.

**Endpoints Used:**
| Endpoint | Purpose |
|----------|---------|
| `/v1/audio/transcriptions` | Transcribe audio to text |
| `/v1/audio/diarization` | Identify speakers |
| `/health` | Health check |
| `/v1/models` | List loaded models |

**Models:**
- **Whisper** (`Systran/faster-whisper-small`): Speech-to-text
- **Segmentation** (`fedirz/segmentation_community_1`): Speaker segmentation
- **Embedding** (`Wespeaker/wespeaker-voxceleb-resnet34-LM`): Speaker identification
- **VAD** (`silero_vad_v5`): Voice activity detection

---

## Request Flow

### 1. File Upload

```
Client                          Broker                         PostgreSQL
  │                               │                               │
  │  POST /upload                 │                               │
  │  [audio file + options]  ────▶│                               │
  │                               │                               │
  │                               │  Save file to disk            │
  │                               │  Extract audio metadata       │
  │                               │                               │
  │                               │  INSERT files                 │
  │                               │──────────────────────────────▶│
  │                               │                               │
  │                               │  INSERT job_metadata          │
  │                               │──────────────────────────────▶│
  │                               │                               │
  │                               │  INSERT pgqueuer (enqueue)    │
  │                               │──────────────────────────────▶│
  │                               │                               │
  │                               │  INSERT job_progress          │
  │                               │──────────────────────────────▶│
  │                               │                               │
  │  {job_id, file_id, status}   │                               │
  │◀──────────────────────────────│                               │
```

### 2. Job Processing

```
Worker                         PostgreSQL                      Broker
  │                               │                               │
  │  SELECT FROM pgqueuer         │                               │
  │  (pgqueuer library polls) ───▶│                               │
  │                               │                               │
  │◀── Job {id, payload}          │                               │
  │                               │                               │
  │  UPDATE pgqueuer              │                               │
  │  SET status='picked' ────────▶│                               │
  │                               │                               │
  │  GET /files/{id}/source       │                               │
  │──────────────────────────────────────────────────────────────▶│
  │                               │                               │
  │◀───────────────────────────────────────────── [audio bytes]   │
  │                               │                               │
  │  [Process with Speaches...]   │                               │
  │                               │                               │
  │  POST /files/{id}/result      │                               │
  │──────────────────────────────────────────────────────────────▶│
  │                               │                               │
  │  Job complete                 │                               │
  │  (pgqueuer marks successful)─▶│                               │
```

### 3. Progress Reporting

```
Worker                         PostgreSQL                      Broker
  │                               │                               │
  │  NOTIFY job_progress          │                               │
  │  {job_id, stage, percent} ───▶│                               │
  │                               │                               │
  │                               │──── NOTIFY ──────────────────▶│
  │                               │     (via LISTEN connection)   │
  │                               │                               │
  │                               │◀── UPDATE job_progress ───────│
  │                               │                               │
```

---

## Processing Stages

Each job goes through these stages:

### Stage: downloading (0% → 100%)

Worker downloads the source audio file from the broker.

```python
await broker.download_source(file_id, audio_path)
```

- 0%: Starting download
- 100%: File saved to worker's temp directory

### Stage: transcribing (0% → 100%)

**This stage currently makes TWO calls to Speaches (see Known Issues).**

#### First Call: Streaming Transcription (0% → 95%)

```python
transcript = await speaches.transcribe_streaming(
    audio_path,
    language=language,
    progress_callback=on_transcription_progress,
)
```

- Calls `/v1/audio/transcriptions` with `stream=true`
- Receives Server-Sent Events (SSE) with progress:
  ```
  data: {"type": "transcript.progress", "segment_index": 1, "total_segments": 3}
  data: {"type": "transcript.text.delta", "delta": " Hello"}
  data: {"type": "transcript.text.done"}
  ```
- Progress: 0% → 31% → 63% → 95% (capped at 95%)

#### Second Call: Full Transcription (95% → 100%)

```python
# Inside transcribe_streaming(), after streaming completes:
return await self.transcribe(audio_path, language)
```

- Calls `/v1/audio/transcriptions` WITHOUT streaming
- Returns full JSON with word-level timestamps
- Word timestamps are REQUIRED for diarization alignment
- Progress: 95% → 100%

**Why two calls?** See "Known Issues" section below.

### Stage: diarizing (0% → 100%)

```python
speaker_segments = await speaches.diarize(audio_path)
transcript = merge_transcript_with_speakers(transcript, speaker_segments)
```

- Calls `/v1/audio/diarization`
- Returns speaker segments:
  ```json
  [
    {"start": 0.0, "end": 2.5, "speaker": "SPEAKER_00"},
    {"start": 2.5, "end": 5.0, "speaker": "SPEAKER_01"}
  ]
  ```
- Merges speaker labels into transcript segments
- 0%: Starting diarization
- 100%: Speakers identified and merged

### Stage: uploading (0% → 100%)

```python
await broker.upload_result(file_id, outputs, transcript)
```

- Generates output formats (JSON, SRT, TXT)
- Uploads to broker via `POST /files/{file_id}/result`
- 0%: Starting upload
- 100%: Results saved

### Stage: complete (100%)

Job finished successfully. Results available for download.

---

## Output Formats

### JSON (transcript.json)

Full transcript with all metadata:

```json
{
  "text": "Hello world",
  "language": "en",
  "duration": 2.5,
  "segments": [
    {
      "start": 0.0,
      "end": 1.2,
      "text": "Hello",
      "speaker": "SPEAKER_00",
      "words": [
        {"word": "Hello", "start": 0.0, "end": 0.5}
      ]
    }
  ],
  "speakers": ["SPEAKER_00"]
}
```

### SRT (transcript.srt)

Standard subtitle format:

```
1
00:00:00,000 --> 00:00:01,200
[SPEAKER_00] Hello

2
00:00:01,200 --> 00:00:02,500
[SPEAKER_00] world
```

### TXT (transcript.txt)

Plain text with speaker labels:

```
# Transcription
# Duration: 2.5s
# Language: en
# Speakers: SPEAKER_00

[00:00] [SPEAKER_00] Hello world
```

---

## Known Issues

### Issue: Double Transcription Call

**Problem:** The worker makes two separate calls to Speaches for transcription:
1. Streaming call - for progress updates
2. Sync call - for word timestamps

**Impact:**
- ~2x transcription time
- ~2x GPU usage
- Inefficient

**Why it happens:**
- Streaming mode returns text incrementally but WITHOUT word-level timestamps
- Diarization alignment REQUIRES word timestamps to merge speaker labels
- So we call streaming for progress UX, then sync for actual data

**Potential fixes:**
1. **Upstream fix**: Modify Speaches to return word timestamps in streaming mode
2. **Skip streaming**: Don't use streaming, estimate progress from audio duration
3. **Conditional**: Only do streaming call if client is actively polling progress

**Current mitigation:**
- Progress caps at 95% during streaming
- Shows 100% only after sync call completes
- User sees progress stall at 95% (honest about the wait)

### Issue: VAD Failures on Some Audio

**Problem:** Some audio files fail with:
```
RuntimeError: No clip timestamps found. Set 'vad_filter' to True or provide 'clip_timestamps'.
```

**Cause:** Speaches VAD (Voice Activity Detection) doesn't detect speech in the audio.

**Affected files:** Quiet audio, unusual formats, music-heavy content.

**Workaround:** None currently. These jobs fail with `exception` status.

---

## Database Schema

### files
```sql
CREATE TABLE files (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    original_name VARCHAR(500) NOT NULL,
    source VARCHAR(50) NOT NULL DEFAULT 'api',
    source_path VARCHAR(1000),
    source_client_id VARCHAR(255),
    audio_duration_seconds DOUBLE PRECISION,
    file_size_bytes BIGINT,
    checksum VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### job_metadata
```sql
CREATE TABLE job_metadata (
    job_id INTEGER PRIMARY KEY,
    file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    language VARCHAR(10),
    diarize BOOLEAN DEFAULT TRUE,
    priority INTEGER DEFAULT 0,
    output_formats TEXT[] DEFAULT ARRAY['json', 'txt', 'srt'],
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    processing_time_seconds DOUBLE PRECISION,
    error_message TEXT,
    result_language VARCHAR(10),
    result_speakers TEXT[],
    result_segment_count INTEGER,
    result_word_count INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### job_progress
```sql
CREATE TABLE job_progress (
    job_id INTEGER PRIMARY KEY,
    stage VARCHAR(50) NOT NULL,
    percent INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### job_results
```sql
CREATE TABLE job_results (
    job_id INTEGER PRIMARY KEY,
    result_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

---

## Metrics

### Broker Metrics (Prometheus)

Available at `/metrics`:

- `echo_broker_requests_total` - Total HTTP requests
- `echo_broker_request_duration_seconds` - Request latency
- `echo_broker_jobs_created_total` - Jobs created
- `echo_broker_storage_bytes` - Storage used

### Worker Metrics (Prometheus)

Available at worker's `/metrics` (default port 9090):

- `echo_worker_jobs_processed_total` - Jobs processed
- `echo_worker_job_duration_seconds` - Job processing time
- `echo_worker_transcription_duration_seconds` - Transcription time
- `echo_worker_diarization_duration_seconds` - Diarization time
