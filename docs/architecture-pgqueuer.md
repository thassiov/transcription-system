# Architecture with PGQueuer

> Naming note (2026-12-18): the machine called `gaming-pc` in this document is now `windows-pc` (10.0.0.50). Echo is deployed by CI; see [deployment.md](deployment.md).

This document describes the new architecture using PGQueuer for job management.

## Overview

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              BROKER (LXC)                                    │
│                                                                              │
│  Entrypoints:                                                                │
│  ┌────────────────┐  ┌────────────────┐  ┌────────────────────────────────┐ │
│  │  REST API      │  │  Web UI        │  │  Directory Watcher             │ │
│  │  POST /upload  │  │  Drag & Drop   │  │  @pgq.schedule("*/5 * * * *") │ │
│  └───────┬────────┘  └───────┬────────┘  └───────────────┬────────────────┘ │
│          │                   │                           │                   │
│          └───────────────────┼───────────────────────────┘                   │
│                              │                                               │
│                              ▼                                               │
│                    ┌───────────────────┐                                     │
│                    │  Broker Service   │                                     │
│                    │                   │                                     │
│                    │  1. Receive file  │                                     │
│                    │  2. Extract audio │                                     │
│                    │  3. Get metadata  │                                     │
│                    │  4. Store file    │                                     │
│                    │  5. Enqueue job   │                                     │
│                    └─────────┬─────────┘                                     │
│                              │                                               │
│                              ▼                                               │
│   ┌─────────────────────────────────────────────────────────────────────┐   │
│   │                         PostgreSQL                                   │   │
│   │                                                                      │   │
│   │   pgqueuer table                           File Storage              │   │
│   │   ┌────────────────────────────────┐       /storage/files/           │   │
│   │   │ id: uuid-1234                  │       ├── uuid-1234/            │   │
│   │   │ entrypoint: "transcribe"       │       │   ├── source.wav        │   │
│   │   │ status: queued                 │       │   └── metadata.json     │   │
│   │   │ payload: {                     │       └── uuid-5678/            │   │
│   │   │   "file_id": "uuid-1234",      │           ├── source.wav        │   │
│   │   │   "original_name": "meeting..", │           └── metadata.json     │   │
│   │   │   "duration_seconds": 3600,    │                                  │   │
│   │   │   "language": "auto",          │                                  │   │
│   │   │   "diarize": true              │                                  │   │
│   │   │ }                              │                                  │   │
│   │   └────────────────────────────────┘                                  │   │
│   │                                                                      │   │
│   └─────────────────────────────────────────────────────────────────────┘   │
│                              │                                               │
│                              │ LISTEN/NOTIFY                                 │
│   ┌──────────────────────────┼──────────────────────────────────────────┐   │
│   │  File Server             │                                          │   │
│   │                          │                                          │   │
│   │  GET  /files/{id}/source ──► Stream source audio                    │   │
│   │  POST /files/{id}/result ──► Receive transcription result           │   │
│   │  GET  /files/{id}/result ──► Download transcription files           │   │
│   │                                                                      │   │
│   └──────────────────────────────────────────────────────────────────────┘   │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
                                    │
                                    │ Worker connects to PostgreSQL
                                    │ Worker downloads files via HTTP
                                    │ Worker uploads results via HTTP
                                    ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                             WORKER (gaming-pc)                                │
│                                                                               │
│  pgq run worker:main --max-concurrent-tasks 1                                │
│                                                                               │
│  ┌────────────────────────────────────────────────────────────────────────┐  │
│  │  @pgq.entrypoint("transcribe", serialized_dispatch=True)               │  │
│  │                                                                         │  │
│  │  async def transcribe(job: Job, ctx: Context):                          │  │
│  │      payload = json.loads(job.payload)                                  │  │
│  │      file_id = payload["file_id"]                                       │  │
│  │      broker_url = ctx.resources["broker_url"]                           │  │
│  │                                                                         │  │
│  │      # 1. Download source audio from broker                             │  │
│  │      audio_path = await download_file(                                  │  │
│  │          f"{broker_url}/files/{file_id}/source"                         │  │
│  │      )                                                                  │  │
│  │                                                                         │  │
│  │      # 2. Transcribe with Speaches                                      │  │
│  │      result = await speaches_client.transcribe(                         │  │
│  │          audio_path,                                                    │  │
│  │          language=payload.get("language", "auto"),                      │  │
│  │      )                                                                  │  │
│  │                                                                         │  │
│  │      # 3. Diarize if requested                                          │  │
│  │      if payload.get("diarize", True):                                   │  │
│  │          result = await speaches_client.diarize(audio_path, result)     │  │
│  │                                                                         │  │
│  │      # 4. Upload result to broker                                       │  │
│  │      await upload_result(                                               │  │
│  │          f"{broker_url}/files/{file_id}/result",                        │  │
│  │          result                                                         │  │
│  │      )                                                                  │  │
│  │                                                                         │  │
│  │      # Job completes successfully - PGQueuer marks it done              │  │
│  │                                                                         │  │
│  └────────────────────────────────────────────────────────────────────────┘  │
│                                                                               │
│  Speaches container (localhost:8000)                                         │
│                                                                               │
└───────────────────────────────────────────────────────────────────────────────┘
```

---

## Key Design Decisions

### 1. Worker Connects to PostgreSQL

**Yes, the worker connects directly to PostgreSQL.** This is normal for any queue system:
- RabbitMQ consumers connect to RabbitMQ
- Kafka consumers connect to Kafka
- PGQueuer workers connect to PostgreSQL

The database IS the queue. Worker needs to:
- Receive LISTEN/NOTIFY for new jobs
- Claim jobs with `FOR UPDATE SKIP LOCKED`
- Update heartbeat while processing
- Mark jobs complete/failed

### 2. Job Payload Contains Metadata, Not Files

The job payload is JSON with:
```json
{
  "file_id": "uuid-1234",
  "original_name": "meeting_2026-03-05.mp4",
  "duration_seconds": 3600,
  "file_size_bytes": 157286400,
  "language": "auto",
  "diarize": true,
  "output_formats": ["json", "srt", "txt"]
}
```

The actual audio file is stored on the broker's filesystem and served via HTTP.

### 3. File Transfer via HTTP

Worker downloads source and uploads results via HTTP endpoints on the broker:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/files/{id}/source` | GET | Download source audio (WAV) |
| `/files/{id}/result` | POST | Upload transcription result (JSON + files) |
| `/files/{id}/result` | GET | Download transcription outputs |

### 4. Result Handling

When the worker completes a job:

1. **Upload result to broker** via `POST /files/{id}/result`
   - Multipart form with JSON result + SRT/VTT/TXT files
   - Broker saves to `/storage/files/{id}/outputs/`

2. **Job marked successful** by PGQueuer automatically
   - Worker function returns normally = success
   - Worker function raises exception = failure

3. **Broker can query job status** via PGQueuer
   - `CompletionWatcher` to wait for specific job
   - Or poll `pgqueuer` table directly

**Q: Can we send result data in the job completion event?**

Not directly - PGQueuer's completion is just a status change in the database. But we can:
- Store result in a separate `results` table keyed by job_id
- Or upload via HTTP (simpler, what we're proposing)

---

## File Flow: Upload via REST API

```
1. User uploads video via POST /upload
   │
   ▼
2. Broker receives file, saves to temp
   │
   ▼
3. Broker extracts audio (ffmpeg)
   ├── Input: /tmp/upload_abc123.mp4 (original video)
   └── Output: /storage/files/{job_id}/source.wav
   │
   ▼
4. Broker gets metadata
   ├── Duration (ffprobe)
   ├── File size
   └── Generate job_id (UUID)
   │
   ▼
5. Broker saves metadata
   └── /storage/files/{job_id}/metadata.json
   │
   ▼
6. Broker enqueues job
   └── pgqueuer.enqueue("transcribe", payload_json)
   │
   ▼
7. (Optional) Keep original video?
   ├── YES: Move to /storage/files/{job_id}/original.mp4
   └── NO: Delete temp file
   │
   ▼
8. Return job_id to user
   └── {"job_id": "uuid-1234", "status": "queued"}
```

---

## File Flow: Directory Watching

```
1. Scheduled task runs every 5 minutes
   │
   ▼
2. Scan watch directories for new files
   ├── /mnt/media/recordings/inbox/
   └── /mnt/media/meetings/inbox/
   │
   ▼
3. For each new file:
   │
   ├── 3a. Check file stability (not being written)
   │
   ├── 3b. Move to processing directory
   │       /mnt/media/recordings/processing/{filename}
   │
   ├── 3c. Extract audio if video
   │       → /storage/files/{job_id}/source.wav
   │
   ├── 3d. Get metadata, save to metadata.json
   │
   ├── 3e. Enqueue job with payload
   │
   └── 3f. Move original to archive (or delete)
           /mnt/media/recordings/archive/{filename}
   │
   ▼
4. Job processes (worker pulls from queue)
   │
   ▼
5. On completion:
   ├── Worker uploads result to broker
   ├── Broker saves to /storage/files/{job_id}/outputs/
   └── (Optional) Copy outputs to original directory
       /mnt/media/recordings/completed/{filename}.json
       /mnt/media/recordings/completed/{filename}.srt
```

---

## Directory Structure

### Broker Filesystem

```
/storage/
├── files/                          # Job-specific files
│   ├── uuid-1234/
│   │   ├── metadata.json           # Job metadata
│   │   ├── source.wav              # Extracted audio
│   │   ├── original.mp4            # Original video (optional)
│   │   └── outputs/                # Transcription results
│   │       ├── transcript.json
│   │       ├── transcript.srt
│   │       ├── transcript.vtt
│   │       └── transcript.txt
│   └── uuid-5678/
│       └── ...
│
├── uploads/                        # Temporary upload directory
│   └── (files pending processing)
│
└── watch/                          # Watch directory inbox
    ├── inbox/                      # New files land here
    ├── processing/                 # Currently being processed
    ├── completed/                  # Done (with transcripts)
    └── failed/                     # Processing failed
```

### Network Share Option

Later, when NAS storage is available:

```
/mnt/nas/transcription/
├── files/                          # Same structure as above
├── uploads/
└── watch/
```

For now, use PVE host storage via bind mount:
```
/mnt/sda-storage/transcription/     # On pve-personal
    └── (mounted to LXC as /storage)
```

---

## Metadata Schema

### metadata.json (per job)

```json
{
  "job_id": "uuid-1234",
  "created_at": "2026-03-05T15:30:00Z",
  
  "source": {
    "original_name": "meeting_2026-03-05.mp4",
    "original_path": "/mnt/media/recordings/inbox/meeting.mp4",
    "original_size_bytes": 1572864000,
    "original_format": "mp4",
    "entry_point": "directory_watch"
  },
  
  "audio": {
    "path": "source.wav",
    "duration_seconds": 3600.5,
    "sample_rate": 16000,
    "channels": 1,
    "extracted_at": "2026-03-05T15:30:05Z"
  },
  
  "options": {
    "language": "auto",
    "diarize": true,
    "output_formats": ["json", "srt", "txt"]
  }
}
```

### Job Payload (in PGQueuer)

```json
{
  "file_id": "uuid-1234",
  "broker_file_url": "http://broker.grid.local:8080/files/uuid-1234/source",
  "original_name": "meeting_2026-03-05.mp4",
  "duration_seconds": 3600.5,
  "language": "auto",
  "diarize": true,
  "output_formats": ["json", "srt", "txt"]
}
```

---

## Result Upload

When worker completes transcription, it POSTs to broker:

```http
POST /files/{job_id}/result
Content-Type: multipart/form-data

--boundary
Content-Disposition: form-data; name="result"
Content-Type: application/json

{
  "job_id": "uuid-1234",
  "success": true,
  "processing_time_seconds": 180.5,
  "language": "en",
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [...],
  "word_count": 5432
}
--boundary
Content-Disposition: form-data; name="srt"; filename="transcript.srt"
Content-Type: text/plain

1
00:00:00,000 --> 00:00:05,000
Hello, welcome to the meeting.
...
--boundary--
```

Broker saves:
- `/storage/files/{job_id}/outputs/transcript.json`
- `/storage/files/{job_id}/outputs/transcript.srt`
- etc.

---

## Storage Considerations

### Short Term (Now)

- Use PVE host storage: `/mnt/sda-storage/transcription/`
- Bind mount to LXC: `/storage/`
- Worker downloads via HTTP, doesn't need direct access

### Long Term (When NAS has space)

- Move to NAS: `/mnt/nas/transcription/`
- Either:
  - Mount NAS in LXC (NFS/CIFS)
  - Or keep HTTP-based file transfer (simpler)

### Original Video Storage

Decision needed:
1. **Keep originals**: Store in `/storage/files/{id}/original.mp4`
   - Pro: Can reprocess if needed
   - Con: Uses lots of space

2. **Delete after audio extraction**: Only keep source.wav
   - Pro: Saves space
   - Con: Can't get original back

3. **Archive to cold storage**: Move originals to separate archive
   - Pro: Space efficient, still recoverable
   - Con: More complexity

**Recommendation:** For now, keep originals. Implement archive/cleanup later.

---

## Open Questions

1. **Progress reporting during transcription**
   - Worker updates job status in DB?
   - Or separate status endpoint on broker?
   - PGQueuer has heartbeat, but no progress field

2. **Cleanup policy**
   - How long to keep completed job files?
   - Automatic cleanup after N days?
   - Archive vs delete?

3. **Failure handling**
   - What happens to files on permanent failure?
   - Move to `/failed/` directory?
   - Keep for manual inspection?

4. **Queue persistence on broker restart**
   - Jobs in DB survive restart (good)
   - Files on disk survive restart (good)
   - Upload in progress = lost (need to re-upload)

---

## Next Steps

1. Document the broker API endpoints
2. Define the worker implementation
3. Create database schema (or use PGQueuer's)
4. Implement file server endpoints
5. Test E2E flow
