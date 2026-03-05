# Entrypoints

Echo accepts files for transcription through four entrypoints. All entrypoints ultimately feed into the same PGQueuer job queue.

## Overview

| Entrypoint | Where Files Live | Who Extracts Audio | Use Case |
|------------|------------------|-------------------|----------|
| **REST API** | Uploaded to broker | Broker | Programmatic uploads, integrations |
| **Web UI** | Uploaded to broker | Broker | One-off uploads via browser |
| **Directory Watch** | Broker filesystem | Broker | Server-side recordings (OBS, rsync) |
| **Remote Client** | Your local machine | Client | Bulk processing from laptop/desktop |

## Architecture

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                            Your Machine                                       │
│                                                                               │
│  ┌─────────────────────────────────────────────────────────────────────────┐ │
│  │  Remote Client (Docker container)                                        │ │
│  │                                                                          │ │
│  │  ~/Desktop/*.mkv ──► ffmpeg ──► audio.wav ──► POST /upload              │ │
│  │                                                                          │ │
│  └──────────────────────────────────────────────────────────────────────────┘ │
│                                                                               │
└───────────────────────────────────────┬───────────────────────────────────────┘
                                        │
                                        │ HTTP (audio only, ~50MB)
                                        ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                         Broker (broker.echo.grid.local)                       │
│                                                                               │
│  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────────────────┐   │
│  │  REST API       │  │  Web UI         │  │  Directory Watcher          │   │
│  │  POST /upload   │  │  Drag & Drop    │  │  @pgq.schedule("*/5 ...")   │   │
│  └────────┬────────┘  └────────┬────────┘  └──────────────┬──────────────┘   │
│           │                    │                          │                   │
│           │    ┌───────────────┼──────────────────────────┘                   │
│           │    │               │                                              │
│           ▼    ▼               ▼                                              │
│  ┌────────────────────────────────────────────────────────────────────────┐  │
│  │  File Processor                                                         │  │
│  │                                                                         │  │
│  │  1. Save/receive file                                                   │  │
│  │  2. Extract audio (ffmpeg) if video                                     │  │
│  │  3. Get metadata (duration, size)                                       │  │
│  │  4. Store files: /storage/files/{job_id}/                               │  │
│  │  5. Enqueue job via PGQueuer                                            │  │
│  │                                                                         │  │
│  └───────────────────────────────────┬────────────────────────────────────┘  │
│                                      │                                        │
│                                      ▼                                        │
│                        ┌──────────────────────────┐                           │
│                        │  PGQueuer (PostgreSQL)   │                           │
│                        │  queries.enqueue()       │                           │
│                        └──────────────────────────┘                           │
│                                                                               │
└───────────────────────────────────────────────────────────────────────────────┘
```

---

## 1. REST API

**Endpoint:** `POST /upload`  
**URL:** `http://broker.echo.grid.local/upload`

**Purpose:** Accept file uploads via HTTP for transcription.

**Use cases:**
- `curl` uploads from terminal
- Integration with external tools/scripts
- Automated pipelines
- Remote client audio uploads

**Request:**
```bash
curl -X POST http://broker.echo.grid.local/upload \
  -F "file=@recording.mp4" \
  -F 'options={"language":"auto","diarize":true}'
```

**Response (202 Accepted):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "queued",
  "original_name": "recording.mp4",
  "duration_seconds": 3600.5,
  "message": "File queued for transcription"
}
```

**Options:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `language` | string | `"auto"` | Language code or "auto" |
| `diarize` | boolean | `true` | Enable speaker identification |
| `priority` | integer | `0` | Job priority (higher = sooner) |
| `output_formats` | array | `["json","srt","txt"]` | Formats to generate |

**Supported formats:**
- Video: `.mp4`, `.mkv`, `.webm`, `.mov`, `.avi`
- Audio: `.mp3`, `.wav`, `.flac`, `.m4a`, `.ogg`

---

## 2. Web UI

**URL:** `http://echo.grid.local` (redirects to broker UI)

**Purpose:** Browser-based uploads with visual feedback.

**Use cases:**
- Quick one-off uploads
- Non-technical users
- Visual progress tracking

**Features:**
- Drag & drop file zone
- Click to browse
- Upload progress bar
- Real-time job status via SSE
- Queue overview

**Flow:**
```
User drops file ──► JavaScript FormData ──► POST /upload ──► job_id
                                                               │
                                               SSE /jobs/{id}/progress/stream
                                                               │
                                                               ▼
                                                        Progress bar updates
```

---

## 3. Directory Watching

**Purpose:** Automatically process files that appear in designated directories.

**Use cases:**
- OBS recordings landing in a folder
- rsync/rclone from other machines
- Automated recording workflows
- Batch processing existing archives

**How it works:**

The broker runs a scheduled task (via PGQueuer `@pgq.schedule`) that:
1. Scans configured directories every N minutes
2. Finds new video/audio files
3. Checks file stability (not still being written)
4. Extracts audio and enqueues jobs

**Directory structure:**
```
/storage/watch/
├── inbox/              # New files land here
│   └── meeting.mkv     # Detected, will be processed
├── processing/         # Files being processed (moved here)
│   └── call.mkv
├── completed/          # Successfully transcribed
│   └── interview/
│       ├── interview.mkv
│       ├── transcript.json
│       └── transcript.srt
└── failed/             # Processing errors
    └── corrupted.mkv
```

**Configuration:**
```yaml
watch:
  directories:
    - /storage/watch/inbox
  poll_interval: 300  # 5 minutes
  stable_seconds: 10  # Wait for file to stop changing
  extensions:
    - .mp4
    - .mkv
    - .webm
    - .mp3
    - .wav
```

---

## 4. Remote Client

**Purpose:** Process videos on YOUR machine without uploading full videos.

> **Note:** The remote client handles files differently than server-side directory watching. See [File Handling: Server vs Client](#file-handling-server-vs-client) at the end of this document for the rationale.

**Use cases:**
- 64 MKV files on your Desktop
- Bulk processing from laptop
- Slow upload connection
- Keep originals local

**How it works:**

A Docker container runs on your machine:
1. Scans mounted directory for video/audio files
2. Extracts audio locally (ffmpeg) → ~50MB instead of 2GB
3. Uploads audio to broker
4. Tracks job IDs in local SQLite registry
5. Polls for completion, downloads results
6. Organizes output alongside originals

**Usage:**
```bash
# Mount your directory, process everything
docker run \
  -v ~/Desktop:/data \
  -v ~/.local/share/echo:/registry \
  -e BROKER_URL=http://broker.echo.grid.local \
  echo-client --sync
```

**Modes:**

| Mode | Behavior |
|------|----------|
| `--submit-only` | Upload all, exit immediately |
| `--sync` | Upload all, wait for results, download |
| `--watch` | Continuous monitoring for new files |

**Output structure (after completion):**
```
~/Desktop/
├── 2026-02-09 13-31-01/              # Folder created
│   ├── 2026-02-09 13-31-01.mkv       # Original moved here
│   ├── transcript.json
│   ├── transcript.srt
│   └── transcript.txt
├── 2026-02-10 10-59-54/
│   └── ...
├── 2026-02-11 12-01-23.mkv           # Still pending
└── ...
```

**Resume support:**

Local SQLite registry tracks:
- Which files have been submitted
- Job IDs from broker
- Completion status

If disconnected, next run resumes where it left off.

---

## Entrypoint Comparison

| Feature | REST API | Web UI | Dir Watch | Remote Client |
|---------|----------|--------|-----------|---------------|
| Where files live | Uploaded | Uploaded | Broker | Your machine |
| Who extracts audio | Broker | Broker | Broker | **Client** |
| Upload size | Full file | Full file | N/A | **Audio only** |
| Progress feedback | Poll/SSE | SSE | Logs | CLI output |
| Resume on disconnect | No | No | Yes | **Yes** |
| Batch processing | Manual | Manual | Automatic | **Automatic** |

---

## Common Flow

Regardless of entrypoint, the flow converges:

```
Entrypoint ──► Audio file on broker ──► PGQueuer job ──► Worker processes
                                                              │
                                                              ▼
                                                    Results stored on broker
                                                              │
                                              ┌───────────────┼───────────────┐
                                              ▼               ▼               ▼
                                          Web UI        Remote Client    API download
                                         displays        downloads        GET /files/
                                         results         results           {id}/result
```

**Job payload (same for all entrypoints):**
```json
{
  "file_id": "550e8400-e29b-41d4-a716-446655440000",
  "original_name": "meeting.mkv",
  "duration_seconds": 3600.5,
  "source": "rest_api",
  "language": "auto",
  "diarize": true,
  "output_formats": ["json", "srt", "txt"]
}
```

---

## DNS & URLs

| Name | URL | Purpose |
|------|-----|---------|
| `echo.grid.local` | `http://echo.grid.local` | Web UI (port 80) |
| `broker.echo.grid.local` | `http://broker.echo.grid.local` | API endpoints |
| `worker.echo.grid.local` | Internal | Worker service (not exposed) |

The Web UI at `echo.grid.local` is served by the broker on port 80 (iptables redirect from 8080).

---

## File Handling: Server vs Client

The server-side directory watcher and the remote client handle files differently. This is intentional.

### Server (Directory Watch) - Transition Directories

```
/storage/watch/
├── inbox/              # New files land here
│   └── meeting.mkv     # Detected
│
├── processing/         # Moved here while processing
│   └── call.mkv        # In progress
│
├── completed/          # Success - moved here with transcripts
│   └── interview/
│       ├── interview.mkv
│       ├── transcript.json
│       └── transcript.srt
│
└── failed/             # Errors - moved here for inspection
    └── corrupted.mkv
```

**Flow:**
```
inbox/ ──► processing/ ──► completed/{name}/
                │
                └──► failed/
```

### Remote Client - In-Place Processing

```
~/Desktop/
├── 2026-02-09 13-31-01.mkv          # Pending (original location)
├── 2026-02-10 10-59-54.mkv          # Pending
│
├── 2026-02-11 12-01-23/             # Completed - folder created in place
│   ├── 2026-02-11 12-01-23.mkv      # Original moved inside
│   ├── transcript.json
│   └── transcript.srt
```

**Flow:**
```
file.mkv ──► (extract, upload, wait) ──► file/
                                          ├── file.mkv
                                          └── transcript.*
```

### Why They're Different

| Aspect | Server Watch | Remote Client |
|--------|--------------|---------------|
| **Transition dirs** | Yes (inbox → processing → completed) | No |
| **File movement during processing** | Moves to `processing/` | Stays in place |
| **Output location** | `completed/{name}/` subdirectory | Same directory as original |
| **Failed files** | Moved to `failed/` | Stays in place (marked in registry) |
| **State tracking** | File location = state | SQLite registry = state |

### Rationale

**Server watch** operates as an automated pipeline:
- Files may come from rsync, OBS, or other automated tools
- Moving to `processing/` prevents re-detection by the watcher
- Moving to `completed/` or `failed/` gives clear visual status
- Operators need visibility into the pipeline state

**Remote client** operates on YOUR personal files:
- It's your Desktop - you don't want files suddenly moving to different folders
- The SQLite registry tracks state, not file location
- Minimal disruption to your file organization
- You can see what's done by the presence of the output folder

### Client Configuration Option

The remote client can optionally use server-style directories:

```yaml
# ~/.local/share/echo/config.yaml
output:
  mode: in_place     # Create folder alongside original (default)
  # mode: separate   # Move to separate completed/ directory
```
