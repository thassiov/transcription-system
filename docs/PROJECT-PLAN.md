# Echo - Transcription System Project Plan

> Naming note (2026-12-18): the machine called `gaming-pc` in this document is now `windows-pc` (10.0.0.50). Echo is deployed by CI; see [deployment.md](deployment.md).

## Overview

Echo is a distributed transcription system with speaker diarization. It consists of:

| Component | Location | Purpose |
|-----------|----------|---------|
| **Broker** | LXC on pve-personal | Job queue, file storage, web UI, API |
| **Worker** | gaming-pc (WSL) | GPU transcription with Speaches |
| **Remote Client** | Any machine (Docker) | Batch processing from local files |

## DNS & URLs

| Name | URL | Purpose |
|------|-----|---------|
| `echo.grid.local` | Port 80 | Web UI (iptables redirect from 8080) |
| `broker.echo.grid.local` | Port 8080 | API endpoints |
| `worker.echo.grid.local` | Port 9000 | Worker (internal, not exposed) |
| `postgres.grid.local` | Port 5432 | Database |

---

## Architecture

```
                                    ┌─────────────────────────────────────┐
                                    │         Your Machine                │
                                    │                                     │
                                    │  ┌─────────────────────────────┐   │
                                    │  │     Remote Client           │   │
                                    │  │     (Docker container)      │   │
                                    │  │                             │   │
                                    │  │  ~/files/*.mkv              │   │
                                    │  │       │                     │   │
                                    │  │       ▼ ffmpeg              │   │
                                    │  │  audio.wav ──► POST /upload │   │
                                    │  │                             │   │
                                    │  └─────────────────────────────┘   │
                                    │                │                    │
                                    └────────────────┼────────────────────┘
                                                     │
┌────────────────────────────────────────────────────┼───────────────────────────────────────┐
│                                 grid.local         │                                        │
│                                                    ▼                                        │
│  ┌───────────────────────────────────────────────────────────────────────────────────────┐ │
│  │                           Broker (broker.echo.grid.local)                              │ │
│  │                                                                                        │ │
│  │  ┌────────────┐   ┌────────────┐   ┌────────────────────┐   ┌───────────────────────┐ │ │
│  │  │  REST API  │   │  Web UI    │   │  Directory Watch   │   │  Progress Listener    │ │ │
│  │  │  /upload   │   │  /         │   │  @schedule("*/5")  │   │  LISTEN job_progress  │ │ │
│  │  └─────┬──────┘   └─────┬──────┘   └─────────┬──────────┘   └───────────┬───────────┘ │ │
│  │        │                │                    │                          │             │ │
│  │        └────────────────┼────────────────────┘                          │             │ │
│  │                         │                                               │             │ │
│  │                         ▼                                               │             │ │
│  │              ┌──────────────────────┐                                   │             │ │
│  │              │  File Processor      │                                   │             │ │
│  │              │                      │                                   │             │ │
│  │              │  1. Save file        │                                   │             │ │
│  │              │  2. Extract audio    │                                   │             │ │
│  │              │  3. Store metadata   │                                   │             │ │
│  │              │  4. Enqueue job      │                                   │             │ │
│  │              └──────────┬───────────┘                                   │             │ │
│  │                         │                                               │             │ │
│  │                         ▼                                               ▼             │ │
│  │              ┌────────────────────────────────────────────────────────────────────┐   │ │
│  │              │                         PostgreSQL                                  │   │ │
│  │              │                                                                     │   │ │
│  │              │   PGQueuer tables        Echo tables          NOTIFY channel       │   │ │
│  │              │   ┌─────────────┐        ┌─────────────┐      ┌────────────────┐   │   │ │
│  │              │   │ pgqueuer    │        │ files       │      │ job_progress   │   │   │ │
│  │              │   │ pgqueuer_*  │        │ job_metadata│      │ (via NOTIFY)   │   │   │ │
│  │              │   └─────────────┘        │ job_results │      └────────────────┘   │   │ │
│  │              │                          └─────────────┘                           │   │ │
│  │              └────────────────────────────────────────────────────────────────────┘   │ │
│  │                                            │                                          │ │
│  │                                            │ File storage: /storage/files/{id}/       │ │
│  │                                            │                                          │ │
│  └────────────────────────────────────────────┼──────────────────────────────────────────┘ │
│                                               │                                            │
│                                               │ LISTEN/NOTIFY + HTTP file transfer        │
│                                               ▼                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐  │
│  │                           Worker (gaming-pc WSL)                                     │  │
│  │                                                                                      │  │
│  │   PGQueuer Worker                                                                    │  │
│  │   ┌────────────────────────────────────────────────────────────────────────────┐    │  │
│  │   │  @pgq.entrypoint("transcribe", serialized_dispatch=True)                   │    │  │
│  │   │                                                                             │    │  │
│  │   │  1. Claim job from queue                                                    │    │  │
│  │   │  2. Download audio: GET /files/{id}/source                                  │    │  │
│  │   │  3. pg_notify('job_progress', ...)                                         │    │  │
│  │   │  4. Call Speaches: /v1/audio/transcriptions                                 │    │  │
│  │   │  5. pg_notify('job_progress', ...)                                         │    │  │
│  │   │  6. Call Speaches: /v1/audio/diarization                                    │    │  │
│  │   │  7. pg_notify('job_progress', ...)                                         │    │  │
│  │   │  8. Upload results: POST /files/{id}/result                                 │    │  │
│  │   │  9. Job complete (PGQueuer marks successful)                                │    │  │
│  │   │                                                                             │    │  │
│  │   └────────────────────────────────────────────────────────────────────────────┘    │  │
│  │                                                                                      │  │
│  │   ┌──────────────────────────────────────────────────────────────────────────────┐  │  │
│  │   │  Speaches (localhost:8000)                                                    │  │  │
│  │   │  - Whisper transcription (GPU)                                                │  │  │
│  │   │  - ONNX diarization (GPU)                                                     │  │  │
│  │   └──────────────────────────────────────────────────────────────────────────────┘  │  │
│  │                                                                                      │  │
│  └──────────────────────────────────────────────────────────────────────────────────────┘  │
│                                                                                            │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## Components

### 1. Broker

**Location:** LXC container on pve-personal  
**DNS:** broker.echo.grid.local (10.0.0.66)  
**Port:** 8080 (80 via iptables redirect)

**Responsibilities:**
- REST API for file uploads
- Web UI for job monitoring
- Directory watching for auto-processing
- File storage and serving
- Job enqueueing via PGQueuer
- Progress aggregation via NOTIFY listener
- SSE streaming to dashboard

**Technology:**
- Python 3.12, FastAPI
- PGQueuer (for scheduled tasks like dir watching)
- asyncpg for PostgreSQL
- ffmpeg for audio extraction

### 2. Worker

**Location:** gaming-pc (WSL + Docker)  
**DNS:** worker.echo.grid.local (10.0.0.158)  
**Port:** 9000

**Responsibilities:**
- Pull jobs from PGQueuer queue
- Download audio files from broker
- Transcribe with Speaches
- Diarize with Speaches
- Send progress updates via pg_notify
- Upload results to broker

**Technology:**
- Python 3.12
- PGQueuer worker (`pgq run`)
- Existing `server.py` logic (adapted)
- Speaches container (GPU)

**Current state:** Worker code exists and is robust. Changes needed:
1. Replace Flask HTTP server with PGQueuer entrypoint
2. Replace `status_callback` with `pg_notify`
3. Download file from broker instead of receiving via POST
4. Upload results to broker instead of returning in response

### 3. Remote Client

**Location:** Any machine (Docker container)  
**Purpose:** Batch process local files

**Responsibilities:**
- Scan local directories for video/audio
- Extract audio locally (ffmpeg)
- Upload audio to broker
- Track jobs in local SQLite registry
- Download results when complete

**Technology:**
- Python 3.12
- Docker container
- httpx for HTTP
- SQLite for local registry
- ffmpeg for audio extraction

---

## Database

**Host:** postgres.grid.local  
**Database:** echo  
**User:** echo

### Tables

| Table | Owner | Purpose |
|-------|-------|---------|
| `pgqueuer` | PGQueuer | Job queue |
| `pgqueuer_statistics` | PGQueuer | Job stats |
| `pgqueuer_schedules` | PGQueuer | Cron schedules |
| `files` | Echo | File metadata |
| `job_metadata` | Echo | Extended job info |
| `job_progress` | Echo | Progress updates |
| `job_results` | Echo | Transcription outputs |

### Setup

```bash
# Create database
psql -h postgres.grid.local -U postgres
CREATE DATABASE echo;
CREATE USER echo WITH PASSWORD '<password>';
GRANT ALL PRIVILEGES ON DATABASE echo TO echo;
\c echo
GRANT ALL ON SCHEMA public TO echo;

# Install PGQueuer schema
pgq install --dsn postgresql://echo:pass@postgres.grid.local/echo

# Apply Echo schema
psql -h postgres.grid.local -U echo -d echo -f docs/schema.sql
```

---

## Implementation Plan

### Phase 1: Broker (New)

Create the broker service from scratch:

1. **FastAPI app structure**
   - `/upload` - File upload endpoint
   - `/jobs/{id}` - Job status
   - `/jobs/batch` - Batch status check
   - `/files/{id}/source` - Serve audio
   - `/files/{id}/result` - Receive/serve results
   - `/jobs/{id}/progress` - Progress polling
   - `/jobs/{id}/progress/stream` - SSE stream
   - `/health`, `/metrics`

2. **File processor**
   - Save uploaded file
   - Extract audio with ffmpeg
   - Get metadata (duration, size)
   - Store in `/storage/files/{id}/`
   - Create records in `files` and `job_metadata`
   - Enqueue job via PGQueuer

3. **Progress listener**
   - LISTEN on `job_progress` channel
   - Update `job_progress` table
   - Broadcast to SSE clients

4. **Directory watcher**
   - PGQueuer scheduled task
   - Scan configured directories
   - Process new files

5. **Web UI**
   - Dashboard showing queue status
   - File upload zone
   - Real-time progress via SSE

### Phase 2: Worker Adaptation

Adapt existing worker code for PGQueuer:

1. **Create PGQueuer entrypoint**
   ```python
   @pgq.entrypoint("transcribe", serialized_dispatch=True)
   async def transcribe(job: Job, ctx: Context):
       # Reuse existing process_audio() logic
   ```

2. **Replace progress callback**
   - Current: `status_callback(stage, progress)`
   - New: `pg_notify('job_progress', payload)`

3. **Add file download**
   - Download from `GET /files/{id}/source`
   - Save to temp directory

4. **Add result upload**
   - Upload to `POST /files/{id}/result`
   - Include JSON, SRT, TXT

5. **Keep existing logic**
   - `transcribe_with_speaches()`
   - `diarize_with_speaches()`
   - `merge_transcript_with_speakers()`
   - Cancellation support

### Phase 3: Remote Client (New)

Create the Docker-based remote client:

1. **Scanner** - Find video/audio files
2. **Extractor** - ffmpeg audio extraction
3. **Uploader** - POST to broker
4. **Tracker** - SQLite registry
5. **Downloader** - GET results
6. **Organizer** - Create output directories

### Phase 4: Deployment

1. **Rename repo** - `echo` → `echo`
2. **Update Terraform** - LXC config for broker
3. **Update Ansible** - Deployment playbook
4. **DNS setup** - OPNsense overrides
5. **Deploy broker** - LXC on pve-personal
6. **Update worker** - Redeploy on gaming-pc
7. **Test E2E** - Full flow

---

## File Structure (Target)

```
echo/
├── README.md
├── CLAUDE.md
│
├── broker/                    # Broker service (NEW)
│   ├── main.py               # FastAPI app
│   ├── routes/
│   │   ├── upload.py
│   │   ├── jobs.py
│   │   └── files.py
│   ├── services/
│   │   ├── file_processor.py
│   │   ├── progress_listener.py
│   │   └── directory_watcher.py
│   ├── config.py
│   ├── requirements.txt
│   └── Dockerfile
│
├── worker/                    # Worker service (ADAPT)
│   ├── main.py               # PGQueuer entrypoint (NEW)
│   ├── transcribe.py         # Job handler (ADAPT from server.py)
│   ├── speaches_client.py    # Speaches API (KEEP)
│   ├── broker_client.py      # Broker API (NEW)
│   ├── progress.py           # NOTIFY-based progress (NEW)
│   ├── config.py
│   ├── requirements.txt
│   ├── Dockerfile
│   └── docker-compose.yml
│
├── client/                    # Remote client (NEW)
│   ├── main.py
│   ├── scanner.py
│   ├── extractor.py
│   ├── uploader.py
│   ├── registry.py
│   ├── config.py
│   ├── requirements.txt
│   └── Dockerfile
│
├── shared/                    # Shared code
│   └── formatters.py         # SRT, VTT, TXT generators
│
├── docs/                      # Documentation
│   ├── PROJECT-PLAN.md       # This file
│   ├── entrypoints.md
│   ├── architecture-pgqueuer.md
│   ├── broker-api.md
│   ├── worker-implementation.md
│   ├── remote-client.md
│   ├── progress-reporting.md
│   ├── pgqueuer-features.md
│   └── schema.sql
│
├── deploy/                    # Deployment configs
│   ├── terraform/
│   └── ansible/
│
└── tests/
    ├── test_broker.py
    ├── test_worker.py
    └── test_client.py
```

---

## Migration from Current Code

### Keep (Reuse)

| File | What to Keep |
|------|--------------|
| `worker/server.py` | `transcribe_with_speaches()`, `diarize_with_speaches()`, `merge_transcript_with_speakers()`, `process_audio()` |
| `orchestrator/formatter.py` | SRT, VTT, TXT generation (if exists) |

### Discard

| File | Why |
|------|-----|
| `orchestrator/watcher.py` | Replace with PGQueuer scheduled task |
| `orchestrator/client.py` | Replace with PGQueuer job dispatch |
| `orchestrator/jobs.py` | Replace with PGQueuer |
| `orchestrator/dashboard.py` | Replace with new broker web UI |
| `orchestrator/celery_client.py` | Not using Celery |
| `shared/schema.sql` | Replace with new schema |
| `shared/models.py` | Not using SQLAlchemy |
| `shared/db.py` | Replace with asyncpg |

---

## Timeline Estimate

| Phase | Effort | Dependencies |
|-------|--------|--------------|
| Phase 1: Broker | 2-3 sessions | None |
| Phase 2: Worker | 1-2 sessions | Broker API defined |
| Phase 3: Client | 1-2 sessions | Broker API working |
| Phase 4: Deploy | 1 session | All components ready |

---

## Open Questions

1. **Storage cleanup** - How long to keep files? Auto-delete after N days?
2. **Large file handling** - Stream uploads for >1GB files?
3. **Multi-worker** - Support multiple workers in the future?
4. **Authentication** - API keys for external access?

---

## References

- [PGQueuer Docs](https://janbjorge.github.io/pgqueuer/)
- [Speaches API](https://github.com/speaches-ai/speaches)
- [FastAPI](https://fastapi.tiangolo.com/)
- [SSE with FastAPI](https://github.com/sysid/sse-starlette)
