# Worker (whisper-server) Architecture

> Status note (2026-12-18): this document describes the earlier `whisper-server` design, a REST service on port 9000. The worker that runs today is the PGQueuer worker in `worker/`, which takes jobs from PostgreSQL and calls Speaches (port 8000, Docker network only) on windows-pc, formerly called `gaming-pc`. See [worker-implementation.md](worker-implementation.md) and [deployment.md](deployment.md).

## Overview

The Worker is responsible for transcribing audio/video files using WhisperX with optional speaker diarization. It runs on a GPU-equipped machine (gaming-pc with GTX 1650 4GB) and exposes a REST API for job submission and monitoring.

**Future naming:** This component will be renamed from `whisper-server` to `worker`.

---

## Data Flow Diagram

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              WORKER (whisper-server)                         │
│                              Port 9000 on gaming-pc                          │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                              │
│   ┌──────────────┐      ┌──────────────┐      ┌──────────────────────────┐  │
│   │  /health     │      │  /status     │      │  /metrics                │  │
│   │  /errors     │      │              │      │  (Prometheus)            │  │
│   └──────────────┘      └──────────────┘      └──────────────────────────┘  │
│          │                     │                         │                   │
│          └─────────────────────┴─────────────────────────┘                   │
│                                │                                             │
│                    Always responsive (threaded Flask)                        │
│                                                                              │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                              │
│   POST /transcribe                                                           │
│          │                                                                   │
│          ▼                                                                   │
│   ┌──────────────┐                                                          │
│   │  Semaphore   │◄─── Only 1 job at a time (returns 503 if busy)           │
│   └──────┬───────┘                                                          │
│          │                                                                   │
│          ▼                                                                   │
│   ┌──────────────┐     ┌─────────────────────────────────────────────────┐  │
│   │  RECEIVING   │────►│  Save multipart file to /tmp/{uuid}/{filename}  │  │
│   │  state       │     └─────────────────────────────────────────────────┘  │
│   └──────┬───────┘                                                          │
│          │                                                                   │
│          ▼                                                                   │
│   ┌──────────────┐     ┌─────────────────────────────────────────────────┐  │
│   │  PROCESSING  │     │                transcribe.py                     │  │
│   │  state       │     │                                                  │  │
│   └──────┬───────┘     │  ┌─────────┐  ┌─────────────┐  ┌───────────┐    │  │
│          │             │  │ LOADING │─►│TRANSCRIBING │─►│ ALIGNING  │    │  │
│          │             │  │ stage   │  │   stage     │  │  stage    │    │  │
│          │             │  └─────────┘  └─────────────┘  └─────┬─────┘    │  │
│          │             │       │              │                │          │  │
│          │             │       ▼              ▼                ▼          │  │
│          │             │  whisperx.     model.         whisperx.         │  │
│          │             │  load_audio()  transcribe()   align()           │  │
│          │             │                                      │          │  │
│          │             │                               ┌──────▼──────┐   │  │
│          │             │                               │ DIARIZING   │   │  │
│          │             │                               │   stage     │   │  │
│          │             │                               └──────┬──────┘   │  │
│          │             │                                      │          │  │
│          │             │                               speaches/         │  │
│          │             │                               diarize()         │  │
│          │             └──────────────────────────────────────┼──────────┘  │
│          │                                                    │              │
│          ▼                                                    ▼              │
│   ┌──────────────┐     ┌─────────────────────────────────────────────────┐  │
│   │    IDLE      │◄────│  Return JSON: segments, speakers, text, etc.   │  │
│   │   state      │     └─────────────────────────────────────────────────┘  │
│   └──────────────┘                                                          │
│          │                                                                   │
│          ▼                                                                   │
│   Cleanup temp dir, release semaphore, maybe unload models (TTL)            │
│                                                                              │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## Timeline: Single Job Happy Path

| # | Phase | State | Stage | What Happens |
|---|-------|-------|-------|--------------|
| 1 | **Request arrives** | - | - | `POST /transcribe` with multipart file |
| 2 | **Validation** | - | - | Check file exists, extension allowed |
| 3 | **Acquire semaphore** | - | - | Non-blocking acquire; if fails -> 503 |
| 4 | **Receive file** | `receiving` | - | Stream file to temp dir |
| 5 | **Load audio** | `processing` | `loading` | `whisperx.load_audio()` - decode to 16kHz PCM |
| 6 | **Transcribe** | `processing` | `transcribing` | `model.transcribe()` - Whisper inference on GPU |
| 7 | **Align** | `processing` | `aligning` | `whisperx.align()` - word-level timestamps (optional) |
| 8 | **Diarize** | `processing` | `diarizing` | Speaches speaker diarization (optional) |
| 9 | **Build response** | `processing` | - | Assemble segments, speakers, full text |
| 10 | **Return result** | `idle` | - | JSON response with transcription |
| 11 | **Cleanup** | `idle` | - | Delete temp file, release semaphore |
| 12 | **Model TTL check** | `idle` | - | Unload models if idle > `WHISPER_MODEL_TTL` |

---

## State Machine

```
        ┌─────────────────────────────────────────┐
        │                                         │
        ▼                                         │
     ┌──────┐    POST /transcribe    ┌───────────┴──┐
     │ IDLE │ ──────────────────────►│  RECEIVING   │
     └──┬───┘                        └───────┬──────┘
        │                                    │
        │                                    │ file saved
        │                                    ▼
        │                            ┌──────────────┐
        │                            │  PROCESSING  │
        │                            │              │
        │                            │ loading ->   │
        │                            │ transcribing │
        │                            │ -> aligning  │
        │                            │ -> diarizing │
        │                            └───────┬──────┘
        │                                    │
        │       success                      │ error
        │◄───────────────────────────────────┤
        │                                    │
        │                                    ▼
        │                            ┌──────────────┐
        │                            │    ERROR     │
        │◄───────────────────────────┤              │
        │      (next request)        └──────────────┘
        │
        ▼
```

### States

| State | Description |
|-------|-------------|
| `idle` | Ready to accept new job |
| `receiving` | File upload in progress |
| `processing` | Transcription pipeline running |
| `error` | Last job failed (resets on next request) |

### Processing Stages

| Stage | Description |
|-------|-------------|
| `loading` | Decoding audio file to 16kHz PCM |
| `transcribing` | Whisper model inference |
| `aligning` | Word-level timestamp alignment |
| `diarizing` | Speaker identification via Speaches |

---

## API Endpoints

### Job Submission

#### `POST /transcribe`

Submit a file for transcription.

**Request:**
- Content-Type: `multipart/form-data`
- Fields:
  - `file` (required): Audio/video file
  - `diarize`: `"true"` | `"false"` (default: `"true"`)
  - `language`: BCP-47 code or `"auto"` (default: `"auto"`)
  - `mode`: `"batch"` | `"stt"` (default: `"batch"`)

**Modes:**
- `batch`: Full pipeline with alignment and diarization (for meeting recordings)
- `stt`: Skip alignment and diarization for low latency (for mobile dictation app)

**Response (success):**
```json
{
  "success": true,
  "duration": 3600.5,
  "language": "en",
  "processing_time": 450.2,
  "realtime_factor": 8.0,
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [
    {"start": 0.0, "end": 4.5, "speaker": "SPEAKER_00", "text": "Hello everyone"}
  ],
  "text": "[SPEAKER_00] Hello everyone...",
  "model": "small",
  "device": "cuda",
  "aligned": true,
  "diarized": true
}
```

**Response (busy):** `503 Service Unavailable`
```json
{
  "error": "Server busy - one transcription at a time",
  "state": "processing",
  "current_file": "meeting.mp4"
}
```

**Supported extensions:** `.mp4`, `.mkv`, `.webm`, `.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`, `.avi`, `.mov`

---

### Observability Endpoints (Always Responsive)

These endpoints remain responsive even during transcription (Flask threaded mode).

#### `GET /health`

Liveness check with GPU info.

```json
{
  "status": "ok",
  "state": "processing",
  "stage": "transcribing",
  "model": "small",
  "device": "cuda",
  "gpu": "NVIDIA GeForce GTX 1650",
  "vram_total": "4.0GB",
  "vram_free": "1.2GB",
  "diarization_available": true
}
```

#### `GET /status`

Detailed current job status.

```json
{
  "state": "processing",
  "stage": "diarizing",
  "file": "meeting-2026-03-02.mp4",
  "file_size_bytes": 524288000,
  "started_at": "2026-03-02T10:30:00"
}
```

#### `GET /metrics`

Prometheus text format metrics.

```
whisper_transcriptions_total 42
whisper_transcriptions_failed_total 2
whisper_audio_seconds_total 86400.00
whisper_processing_seconds_total 10800.00
whisper_currently_processing 1
whisper_current_stage 3
whisper_vram_total_bytes 4294967296
whisper_vram_used_bytes 3221225472
```

#### `GET /errors`

Recent transcription errors (last 100).

```json
[
  {
    "timestamp": "2026-03-02T09:15:00",
    "file": "corrupted.mp4",
    "error": "Audio file appears empty or corrupt"
  }
]
```

---

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `WHISPER_MODEL` | `small` | WhisperX model size (`tiny`, `base`, `small`, `medium`) |
| `WHISPER_BATCH_SIZE` | `4` | Batch size for transcription (reduce if OOM) |
| `WHISPER_MODEL_TTL` | `300` | Seconds to keep model loaded after last use |
| `ECHO_WORKER_SPEACHES_URL` | - | Speaches server URL for transcription/diarization |
| `METRICS_FILE` | `/data/metrics.json` | Persistent metrics storage |
| `ERRORS_FILE` | `/data/errors.json` | Persistent error log |

### Model TTL Behavior

- **TTL > 0**: Model stays loaded for `TTL` seconds after last transcription (warm cache)
- **TTL = 0**: Model unloaded immediately after each transcription (aggressive cleanup)

Warm cache is faster for interactive use; aggressive cleanup is better for long batch runs to prevent VRAM fragmentation.

---

## Concurrency Model

1. **Single GPU, single job**: Only one transcription runs at a time (enforced by semaphore)
2. **Non-blocking rejection**: Second request immediately gets 503, not queued
3. **Thread-safe status**: All shared state protected by fine-grained locks
4. **Responsive monitoring**: `/health`, `/status`, `/metrics` always respond quickly

---

## Error Handling

1. **Validation errors**: Return 400 immediately (bad file type, missing file)
2. **Busy server**: Return 503 with current job info
3. **Transcription errors**: 
   - Log to structured JSON (for Loki)
   - Persist to `/data/errors.json`
   - Return 500 with error message
   - State becomes `error` until next request
4. **OOM errors**: Clear GPU memory and raise (allows retry)

---

## Hardware Requirements

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| GPU VRAM | 4 GB | 6+ GB |
| RAM | 8 GB | 16 GB |
| CUDA | 11.8 | 11.8+ |

With GTX 1650 (4GB), use `small` model and `BATCH_SIZE=4`. For larger files (>2h), consider `WHISPER_MODEL_TTL=0` to prevent VRAM fragmentation.
