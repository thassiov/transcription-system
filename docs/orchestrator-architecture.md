# Orchestrator Architecture

## Overview

The Orchestrator watches directories for new media files and submits them to the Worker for transcription. It handles job queuing, retry logic, output formatting, and provides a web dashboard for monitoring.

**Current location:** Runs as an LXC container or systemd service on a server with access to NAS storage.

---

## System Diagram

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                                  ORCHESTRATOR                                    │
│                            LXC container / systemd service                       │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                  │
│  ┌────────────────────────────────────────────────────────────────────────────┐ │
│  │                           WATCHER (watcher.py)                              │ │
│  │                                                                             │ │
│  │   ┌─────────────┐     ┌─────────────┐     ┌─────────────┐                  │ │
│  │   │  Scan dirs  │────►│  Filter     │────►│  Stability  │                  │ │
│  │   │  (rglob)    │     │  (process?) │     │  check      │                  │ │
│  │   └─────────────┘     └─────────────┘     └──────┬──────┘                  │ │
│  │                                                   │                         │ │
│  │                                                   ▼                         │ │
│  │   ┌───────────────────────────────────────────────────────────────────┐    │ │
│  │   │                    PROCESS FILE LOOP                              │    │ │
│  │   │                                                                   │    │ │
│  │   │  ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐    │    │ │
│  │   │  │ Mark     │───►│ Upload   │───►│ Wait for │───►│ Save     │    │    │ │
│  │   │  │ in-flight│    │ to Worker│    │ result   │    │ outputs  │    │    │ │
│  │   │  └──────────┘    └──────────┘    └──────────┘    └────┬─────┘    │    │ │
│  │   │                                                       │          │    │ │
│  │   │                                                       ▼          │    │ │
│  │   │                                               ┌──────────────┐   │    │ │
│  │   │                                               │ Mark done    │   │    │ │
│  │   │                                               │ (.transcribed)   │    │ │
│  │   │                                               └──────────────┘   │    │ │
│  │   └───────────────────────────────────────────────────────────────────┘    │ │
│  │                                                                             │ │
│  │   On failure:  exponential backoff → retry up to 5x → permanently skip     │ │
│  │                                                                             │ │
│  └─────────────────────────────────────────────────────────────────────────────┘ │
│                                                                                  │
│  ┌────────────────────────────────────────────────────────────────────────────┐ │
│  │                          CLIENT (client.py)                                 │ │
│  │                                                                             │ │
│  │   • Connection pooling (requests.Session)                                   │ │
│  │   • Upload progress tracking                                                │ │
│  │   • Retry on connection errors only (not processing timeouts)               │ │
│  │   • Separate connect/read timeouts                                          │ │
│  │                                                                             │ │
│  └─────────────────────────────────────────────────────────────────────────────┘ │
│                                                                                  │
│  ┌────────────────────────────────────────────────────────────────────────────┐ │
│  │                        FORMATTER (formatter.py)                             │ │
│  │                                                                             │ │
│  │   Result ──┬──► JSON  (.json)  Full data with timestamps, words            │ │
│  │            ├──► SRT   (.srt)   Subtitles for video players                 │ │
│  │            ├──► VTT   (.vtt)   Web subtitles                               │ │
│  │            ├──► TXT   (.txt)   Plain text with speaker labels              │ │
│  │            └──► MD    (.md)    Markdown formatted transcript               │ │
│  │                                                                             │ │
│  └─────────────────────────────────────────────────────────────────────────────┘ │
│                                                                                  │
│  ┌────────────────────────────────────────────────────────────────────────────┐ │
│  │                        DASHBOARD (dashboard.py)                             │ │
│  │                              Port 8080                                      │ │
│  │                                                                             │ │
│  │   • Web UI: queue status, progress, history                                 │ │
│  │   • File upload via browser                                                 │ │
│  │   • REST API: /api/status, /api/upload                                      │ │
│  │   • Prometheus metrics: /metrics                                            │ │
│  │                                                                             │ │
│  └─────────────────────────────────────────────────────────────────────────────┘ │
│                                                                                  │
└─────────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       │ HTTP (POST /transcribe)
                                       ▼
                              ┌─────────────────┐
                              │     WORKER      │
                              │  (gaming-pc)    │
                              │    Port 9000    │
                              └─────────────────┘
```

---

## Component Breakdown

### 1. Watcher (`watcher.py`)

The main orchestration loop.

```
┌─────────────────────────────────────────────────────────────────────┐
│                         MAIN LOOP (run)                              │
│                                                                      │
│   while True:                                                        │
│       run_once()                                                     │
│       sleep(poll_interval)   # default: 30s                         │
│                                                                      │
├─────────────────────────────────────────────────────────────────────┤
│                         run_once()                                   │
│                                                                      │
│   1. Update dashboard state                                          │
│   2. Check worker availability (health check)                        │
│   3. Scan directories for candidate files                            │
│   4. Pre-filter: stability check (parallel, non-blocking)            │
│   5. Process each stable file sequentially                           │
│                                                                      │
└─────────────────────────────────────────────────────────────────────┘
```

**Key Features:**

| Feature | Implementation | Purpose |
|---------|----------------|---------|
| **In-flight tracking (M15)** | `_in_flight` set | Prevents duplicate submissions |
| **Exponential backoff (M17)** | `_failure_counts`, `_next_retry_at` | Avoids hammering on persistent failures |
| **Non-blocking stability (C5)** | Parallel thread checks | Doesn't block loop while checking file stability |
| **Marker files** | `.transcribed` suffix | Tracks completed files across restarts |

### 2. Client (`client.py`)

HTTP client for Worker communication.

| Method | Purpose | Timeout |
|--------|---------|---------|
| `health_check()` | Check worker alive | 10s connect, 10s read |
| `get_status()` | Poll current job status | 10s connect, 5s read |
| `wait_for_server()` | Block until worker ready | Configurable (default 300s) |
| `transcribe()` | Upload file, wait for result | 10s connect, 1h read |

**Retry Logic:**

| Error Type | Behavior |
|------------|----------|
| `ConnectionError` | Retry up to N times |
| `Timeout` (connect) | Retry |
| `Timeout` (read) | **Do NOT retry** (job may be running) |
| `HTTPError` (4xx/5xx) | **Do NOT retry** (application error) |

### 3. Formatter (`formatter.py`)

Converts transcription results to output formats.

| Format | Extension | Use Case |
|--------|-----------|----------|
| JSON | `.json` | Full data, programmatic access |
| SRT | `.srt` | Video player subtitles |
| VTT | `.vtt` | Web video subtitles |
| TXT | `.txt` | Human-readable, copy/paste |
| MD | `.md` | Documentation, notes |

**Segment Validation:**
- Skips segments where `end <= start` (WhisperX alignment bug)
- Handles hour-long timestamps correctly (`HH:MM:SS`)

### 4. Dashboard (`dashboard.py`)

Web UI and API server running on port 8080.

**Endpoints:**

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/` | GET | Web UI |
| `/api/status` | GET | Current state JSON |
| `/api/upload` | POST | Upload file via browser |
| `/metrics` | GET | Prometheus metrics |

**Dashboard State:**

```python
{
    "current_file": "meeting.mp4",
    "current_progress": 45,
    "current_start_time": "2026-03-02T10:00:00",
    "current_duration": 3600.0,
    "pending_files": [...],
    "completed_files": [...],
    "failed_files": [...],
    "server_status": {...},
    "upload_bytes_sent": 52428800,
    "upload_bytes_total": 104857600,
    "whisper_state": "processing",
    "whisper_stage": "transcribing"
}
```

---

## Timeline: Single File Happy Path

| # | Phase | Component | What Happens |
|---|-------|-----------|--------------|
| 1 | **Discovery** | Watcher | `rglob` finds new `.mp4` file |
| 2 | **Filter** | Watcher | Check extension, ignore patterns, not already processed |
| 3 | **In-flight check** | Watcher | Not currently being processed |
| 4 | **Backoff check** | Watcher | Not in retry cooldown |
| 5 | **Stability check** | Watcher | File size unchanged for 10s (not being written) |
| 6 | **Mark in-flight** | Watcher | Add to `_in_flight` set |
| 7 | **Update dashboard** | Dashboard | Show "processing: file.mp4" |
| 8 | **Upload** | Client | `POST /transcribe` with multipart file |
| 9 | **Progress tracking** | Client | Callback updates `upload_bytes_sent` |
| 10 | **Wait for result** | Client | Block until Worker returns (up to 1h) |
| 11 | **Save outputs** | Formatter | Write .json, .srt, .vtt, .txt |
| 12 | **Mark complete** | Watcher | Create `.transcribed` marker file |
| 13 | **Clear in-flight** | Watcher | Remove from `_in_flight` set |
| 14 | **Update dashboard** | Dashboard | Move to completed list |

---

## State Machine

```
                                    ┌─────────────────────────┐
                                    │                         │
        ┌───────────────────────────┤    IDLE (polling)       │◄────────────┐
        │                           │                         │             │
        │                           └───────────┬─────────────┘             │
        │                                       │                           │
        │                              file found & stable                  │
        │                                       │                           │
        │                                       ▼                           │
        │                           ┌─────────────────────────┐             │
        │                           │                         │             │
        │                           │    UPLOADING            │             │
        │                           │    (to Worker)          │             │
        │                           │                         │             │
        │                           └───────────┬─────────────┘             │
        │                                       │                           │
        │                              upload complete                      │
        │                                       │                           │
        │                                       ▼                           │
        │                           ┌─────────────────────────┐             │
        │                           │                         │             │
        │                           │    WAITING              │             │
        │                           │    (for transcription)  │             │
        │                           │                         │             │
        │                           └───────────┬─────────────┘             │
        │                                       │                           │
        │                      ┌────────────────┴────────────────┐          │
        │                      │                                 │          │
        │                   success                            error        │
        │                      │                                 │          │
        │                      ▼                                 ▼          │
        │          ┌───────────────────┐            ┌───────────────────┐   │
        │          │                   │            │                   │   │
        │          │  SAVING OUTPUTS   │            │  RETRY BACKOFF    │   │
        │          │  (.json, .srt...) │            │  (exponential)    │   │
        │          │                   │            │                   │   │
        │          └─────────┬─────────┘            └─────────┬─────────┘   │
        │                    │                                │             │
        │                    │                    ┌───────────┴───────┐     │
        │                    │                    │                   │     │
        │                    │              retries < 5          retries = 5│
        │                    │                    │                   │     │
        │                    │                    ▼                   ▼     │
        │                    │           ┌──────────────┐    ┌─────────────┐│
        │                    │           │ Schedule     │    │ Permanently ││
        │                    │           │ retry        │    │ skip file   ││
        │                    │           └──────┬───────┘    └──────┬──────┘│
        │                    │                  │                   │       │
        │                    └──────────────────┴───────────────────┴───────┘
        │                                       │
        │                                       │
        └───────────────────────────────────────┘
```

---

## Configuration (`config.yaml`)

```yaml
# Worker connection
whisper_server:
  url: "http://gaming-pc.grid.local:9000"
  timeout: 3600          # Read timeout (1 hour)
  retry_attempts: 3      # Connection retries
  retry_delay: 30        # Seconds between retries

# Directories to watch
watch:
  directories:
    - "/storage/recs/inbox"
    - "/storage/recs/meetings"
  extensions:
    - ".mp4"
    - ".mkv"
    - ".webm"
    - ".mp3"
    - ".wav"
  ignore:
    - ".*\\.tmp$"
    - ".*\\.part$"
    - "^\\."              # Hidden files

# Output settings
output:
  mode: "same_folder"     # or "custom_folder"
  custom_folder: "/storage/transcriptions"
  formats:
    - json
    - srt
    - vtt
    - txt

# Transcription options
transcription:
  diarize: true
  language: "auto"        # or "en", "pt", etc.

# Processing behavior
processing:
  stable_seconds: 10      # Wait for file to stop changing
  poll_interval: 30       # Directory scan interval
  skip_existing: true     # Don't re-process
  marker_extension: ".transcribed"

# Dashboard
dashboard:
  enabled: true
  port: 8080

# Logging
logging:
  level: "INFO"
  file: "/var/log/orchestrator.log"
```

---

## Metrics (Prometheus)

| Metric | Type | Description |
|--------|------|-------------|
| `orchestrator_files_discovered_total` | Counter | Files found in watch dirs |
| `orchestrator_files_queued` | Gauge | Current queue depth |
| `orchestrator_queue_bytes_total` | Gauge | Total size of queued files |
| `orchestrator_queue_duration_seconds` | Gauge | Total duration of queued files |
| `orchestrator_files_sent_total` | Counter | Files uploaded to Worker |
| `orchestrator_files_completed_total` | Counter | Successfully processed |
| `orchestrator_files_failed_total` | Counter | Failed (after retries) |
| `orchestrator_bytes_sent_total` | Counter | Bytes uploaded |
| `orchestrator_audio_seconds_total` | Counter | Audio seconds processed |
| `orchestrator_currently_processing` | Gauge | 1 if processing, 0 if idle |
| `orchestrator_current_duration_seconds` | Gauge | Duration of current file |

---

## Error Handling

### Retry Logic

| Failure Type | Retries | Backoff |
|--------------|---------|---------|
| Connection error | 3 | 30s fixed |
| Worker 503 (busy) | Via main loop | Poll interval |
| Worker 500 (error) | 5 | Exponential (60s, 120s, 240s, 480s, 960s) |
| File corrupted | 5 | Exponential |
| Permanent failure | 0 | Skip forever |

### Backoff Formula

```python
delay = 60 * (2 ** (attempt - 1))
# Attempt 1: 60s
# Attempt 2: 120s
# Attempt 3: 240s
# Attempt 4: 480s
# Attempt 5: 960s (16 min)
# Then: permanently skip
```

### Marker Files

After successful transcription, creates:
```
/path/to/meeting.mp4.transcribed
```

Contains:
```yaml
processed_at: "2026-03-02T10:30:00"
duration: 3600.5
language: "en"
speakers:
  - SPEAKER_00
  - SPEAKER_01
processing_time: 450.2
```

---

## File Structure

```
orchestrator/
├── watcher.py              # Main loop, job orchestration
├── client.py               # HTTP client for Worker
├── formatter.py            # Output format converters
├── dashboard.py            # Web UI and API
├── config.yaml             # Default configuration
├── config-nas.yaml         # NAS-specific config
├── requirements.txt        # Python dependencies
├── Dockerfile              # Container build
├── docker-compose.yml      # Container deployment
└── transcription-orchestrator.service  # systemd unit
```

---

## Dependencies

```
flask
flask-cors
requests
requests-toolbelt
pyyaml
```

---

## Deployment

### Systemd Service

```ini
[Unit]
Description=Transcription Orchestrator
After=network.target

[Service]
Type=simple
User=transcription
ExecStart=/opt/orchestrator/venv/bin/python watcher.py /etc/orchestrator/config.yaml
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

### Docker

```bash
docker compose up -d orchestrator
```

Access dashboard at `http://<host>:8080`
