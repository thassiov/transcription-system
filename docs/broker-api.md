# Broker API

The broker exposes a REST API for file uploads, job management, and result retrieval.

## Base URL

```
http://broker.echo.grid.local:8080
```

---

## Endpoints Overview

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/upload` | POST | Upload file for transcription |
| `/jobs` | GET | List jobs |
| `/jobs/{id}` | GET | Get job details |
| `/jobs/{id}` | DELETE | Cancel job |
| `/files/{id}/source` | GET | Download source audio (worker use) |
| `/files/{id}/result` | POST | Upload transcription result (worker use) |
| `/files/{id}/result` | GET | Download transcription outputs |
| `/jobs/{id}/progress` | GET | Get current progress (polling) |
| `/jobs/{id}/progress/stream` | GET | SSE stream for real-time progress |
| `/health` | GET | Health check |
| `/metrics` | GET | Prometheus metrics |

---

## Upload Endpoint

### POST /upload

Upload a file for transcription. Accepts video or audio files.

**Request:**
```http
POST /upload HTTP/1.1
Content-Type: multipart/form-data

--boundary
Content-Disposition: form-data; name="file"; filename="meeting.mp4"
Content-Type: video/mp4

<binary data>
--boundary
Content-Disposition: form-data; name="options"
Content-Type: application/json

{
  "language": "auto",
  "diarize": true,
  "output_formats": ["json", "srt", "txt"],
  "priority": 0
}
--boundary--
```

**Options (all optional):**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `language` | string | `"auto"` | Language code or "auto" for detection |
| `diarize` | boolean | `true` | Enable speaker diarization |
| `output_formats` | array | `["json", "srt", "txt"]` | Output formats to generate |
| `priority` | integer | `0` | Job priority (higher = more urgent) |

**Response (202 Accepted):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "queued",
  "original_name": "meeting.mp4",
  "duration_seconds": 3600.5,
  "file_size_bytes": 52428800,
  "message": "File queued for transcription"
}
```

**Response (400 Bad Request):**
```json
{
  "error": "Invalid file type",
  "detail": "File extension '.txt' not supported. Allowed: .mp4, .mkv, .webm, .mp3, .wav, .flac, .m4a"
}
```

**Response (507 Insufficient Storage):**
```json
{
  "error": "Storage full",
  "detail": "Upload directory has 48.5/50 GB used"
}
```

**Processing steps (internal):**
1. Validate file extension
2. Check storage quota
3. Save to temp location
4. Extract audio (if video) → `/storage/files/{job_id}/source.wav`
5. Get duration via ffprobe
6. Save metadata → `/storage/files/{job_id}/metadata.json`
7. Optionally archive original → `/storage/files/{job_id}/original.{ext}`
8. Enqueue job via PGQueuer
9. Return job_id

---

## Job Endpoints

### GET /jobs

List jobs with optional filters.

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `status` | string | (all) | Filter by status: queued, picked, successful, exception, canceled |
| `limit` | integer | 50 | Max results |
| `offset` | integer | 0 | Pagination offset |

**Response:**
```json
{
  "jobs": [
    {
      "job_id": "550e8400-e29b-41d4-a716-446655440000",
      "status": "successful",
      "original_name": "meeting.mp4",
      "duration_seconds": 3600.5,
      "created_at": "2026-03-05T15:30:00Z",
      "completed_at": "2026-03-05T15:35:30Z",
      "processing_time_seconds": 330
    }
  ],
  "total": 142,
  "limit": 50,
  "offset": 0
}
```

### GET /jobs/{id}

Get detailed job information.

**Response (200 OK):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "successful",
  "original_name": "meeting.mp4",
  "duration_seconds": 3600.5,
  "created_at": "2026-03-05T15:30:00Z",
  "started_at": "2026-03-05T15:30:05Z",
  "completed_at": "2026-03-05T15:35:30Z",
  "processing_time_seconds": 325,
  "options": {
    "language": "auto",
    "diarize": true,
    "output_formats": ["json", "srt", "txt"]
  },
  "result": {
    "language_detected": "en",
    "speakers": ["SPEAKER_00", "SPEAKER_01"],
    "word_count": 5432,
    "segment_count": 247
  },
  "outputs": {
    "json": "/files/550e8400.../result/transcript.json",
    "srt": "/files/550e8400.../result/transcript.srt",
    "txt": "/files/550e8400.../result/transcript.txt"
  }
}
```

**Response (404 Not Found):**
```json
{
  "error": "Job not found",
  "job_id": "invalid-id"
}
```

### POST /jobs/batch

Get status of multiple jobs at once (for remote client efficiency).

**Request:**
```json
{
  "job_ids": [
    "550e8400-e29b-41d4-a716-446655440000",
    "550e8400-e29b-41d4-a716-446655440001",
    "550e8400-e29b-41d4-a716-446655440002"
  ]
}
```

**Response (200 OK):**
```json
{
  "jobs": {
    "550e8400-e29b-41d4-a716-446655440000": {
      "status": "successful",
      "completed_at": "2026-03-05T15:35:30Z"
    },
    "550e8400-e29b-41d4-a716-446655440001": {
      "status": "picked",
      "stage": "transcribing",
      "percent": 45
    },
    "550e8400-e29b-41d4-a716-446655440002": {
      "status": "queued"
    }
  }
}
```

### DELETE /jobs/{id}

Cancel a queued or running job.

**Response (200 OK):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "canceled",
  "message": "Job canceled"
}
```

**Response (409 Conflict):**
```json
{
  "error": "Cannot cancel",
  "detail": "Job already completed"
}
```

---

## File Endpoints

### GET /files/{id}/source

Download the source audio file. Used by worker to fetch the audio for processing.

**Response (200 OK):**
```http
HTTP/1.1 200 OK
Content-Type: audio/wav
Content-Length: 52428800
Content-Disposition: attachment; filename="source.wav"

<binary audio data>
```

**Response (404 Not Found):**
```json
{
  "error": "File not found",
  "job_id": "invalid-id"
}
```

**Note:** This endpoint serves the **extracted audio** (WAV), not the original video.

### POST /files/{id}/result

Upload transcription results. Called by worker when processing completes.

**Request:**
```http
POST /files/{id}/result HTTP/1.1
Content-Type: multipart/form-data

--boundary
Content-Disposition: form-data; name="result"
Content-Type: application/json

{
  "success": true,
  "language": "en",
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [
    {
      "start": 0.0,
      "end": 5.2,
      "text": "Hello, welcome to the meeting.",
      "speaker": "SPEAKER_00",
      "words": [...]
    }
  ],
  "word_count": 5432,
  "processing_time_seconds": 325
}
--boundary
Content-Disposition: form-data; name="srt"; filename="transcript.srt"
Content-Type: text/plain

1
00:00:00,000 --> 00:00:05,200
[SPEAKER_00] Hello, welcome to the meeting.

--boundary
Content-Disposition: form-data; name="txt"; filename="transcript.txt"
Content-Type: text/plain

[00:00:00] SPEAKER_00: Hello, welcome to the meeting.

--boundary--
```

**Response (200 OK):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "result_received",
  "files_saved": ["transcript.json", "transcript.srt", "transcript.txt"]
}
```

**Note:** The worker calls this endpoint, then returns normally from the job function. PGQueuer will mark the job as successful.

### GET /files/{id}/result

Download transcription outputs.

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `format` | string | `"json"` | Output format: json, srt, vtt, txt |

**Response (200 OK):**
```http
HTTP/1.1 200 OK
Content-Type: application/json
Content-Disposition: attachment; filename="transcript.json"

{
  "language": "en",
  "speakers": [...],
  "segments": [...]
}
```

**Response (format=srt):**
```http
HTTP/1.1 200 OK
Content-Type: text/plain
Content-Disposition: attachment; filename="transcript.srt"

1
00:00:00,000 --> 00:00:05,200
[SPEAKER_00] Hello, welcome to the meeting.
```

---

## Progress Endpoints

### GET /jobs/{id}/progress

Get current job progress (polling fallback for clients without SSE support).

**Response (200 OK):**
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "percent": 45,
  "message": "Processing segment 45/100",
  "updated_at": "2026-03-05T15:32:00Z"
}
```

**Stages:**

| Stage | Percent | Description |
|-------|---------|-------------|
| `queued` | 0 | Waiting in queue |
| `downloading` | 0-10 | Worker downloading audio |
| `transcribing` | 10-60 | Whisper processing |
| `diarizing` | 60-90 | Speaker identification |
| `uploading` | 90-99 | Uploading results |
| `complete` | 100 | Finished successfully |
| `failed` | 0 | Processing failed |

### GET /jobs/{id}/progress/stream

Server-Sent Events stream for real-time progress updates.

**Response (200 OK):**
```
Content-Type: text/event-stream

event: progress
data: {"job_id": "550e...", "stage": "transcribing", "percent": 45, "message": "..."}

event: progress
data: {"job_id": "550e...", "stage": "transcribing", "percent": 50, "message": "..."}

event: progress
data: {"job_id": "550e...", "stage": "complete", "percent": 100, "message": "Processing complete"}
```

**Events:**

| Event | Description |
|-------|-------------|
| `progress` | Progress update from worker |
| `ping` | Keepalive (every 30s) |

**Client example (JavaScript):**
```javascript
const eventSource = new EventSource(`/jobs/${jobId}/progress/stream`);

eventSource.addEventListener('progress', (event) => {
    const data = JSON.parse(event.data);
    updateProgressBar(data.percent);
    updateStatusText(data.message);
    
    if (data.stage === 'complete' || data.stage === 'failed') {
        eventSource.close();
    }
});
```

---

## Health & Metrics

### GET /health

Health check endpoint.

**Response (200 OK):**
```json
{
  "status": "healthy",
  "database": "connected",
  "storage": {
    "used_gb": 25.3,
    "total_gb": 100,
    "percent": 25.3
  },
  "worker": {
    "reachable": true,
    "last_heartbeat": "2026-03-05T15:35:00Z"
  }
}
```

### GET /metrics

Prometheus metrics endpoint.

**Response (200 OK):**
```
# HELP transcription_jobs_total Total jobs by status
# TYPE transcription_jobs_total counter
transcription_jobs_total{status="queued"} 5
transcription_jobs_total{status="successful"} 142
transcription_jobs_total{status="exception"} 3

# HELP transcription_processing_seconds Processing time histogram
# TYPE transcription_processing_seconds histogram
transcription_processing_seconds_bucket{le="60"} 10
transcription_processing_seconds_bucket{le="300"} 85
transcription_processing_seconds_bucket{le="600"} 130
transcription_processing_seconds_bucket{le="+Inf"} 142

# HELP transcription_queue_depth Current queue depth
# TYPE transcription_queue_depth gauge
transcription_queue_depth 5
```

---

## Dashboard Endpoints

### GET /

Serve the web dashboard (HTML).

### GET /api/status

Dashboard status API (used by UI).

**Response:**
```json
{
  "current_job": {
    "job_id": "550e8400...",
    "original_name": "meeting.mp4",
    "status": "picked",
    "progress": 45,
    "stage": "transcribing"
  },
  "queue": {
    "pending": 5,
    "processing": 1,
    "completed_today": 12,
    "failed_today": 0
  },
  "worker": {
    "status": "busy",
    "last_heartbeat": "2026-03-05T15:35:00Z"
  }
}
```

---

## Error Responses

All errors follow this format:

```json
{
  "error": "Short error message",
  "detail": "Longer explanation if available",
  "job_id": "uuid if relevant"
}
```

**HTTP Status Codes:**

| Code | Meaning |
|------|---------|
| 200 | Success |
| 202 | Accepted (job queued) |
| 400 | Bad request (validation error) |
| 404 | Not found |
| 409 | Conflict (e.g., can't cancel completed job) |
| 500 | Internal server error |
| 507 | Insufficient storage |

---

## Authentication

Currently: None (internal network only).

Future: Consider API key or JWT if exposed externally.

---

## Rate Limits

None currently. Consider adding if abuse becomes an issue.

---

## Supported File Types

**Video (audio extracted):**
- `.mp4`
- `.mkv`
- `.webm`
- `.mov`
- `.avi`

**Audio (used directly):**
- `.mp3`
- `.wav`
- `.flac`
- `.m4a`
- `.ogg`

**Maximum file size:** 10 GB (configurable)

---

## Example: Full Upload Flow

```bash
# 1. Upload a video file
curl -X POST http://broker:8080/upload \
  -F "file=@meeting.mp4" \
  -F 'options={"language":"auto","diarize":true}'

# Response:
# {"job_id": "550e8400...", "status": "queued", ...}

# 2. Check job status
curl http://broker:8080/jobs/550e8400...

# Response:
# {"status": "picked", "progress": 45, ...}

# 3. Wait for completion, then download result
curl http://broker:8080/files/550e8400.../result?format=srt > transcript.srt
```

---

## Example: Worker Flow

```python
# Worker downloads source audio (NOT the original video)
audio = await http_client.get(f"{broker_url}/files/{job_id}/source")
# Returns: WAV audio file (already extracted from video by broker)

# Worker processes with Speaches
result = await speaches.transcribe(audio)
result = await speaches.diarize(audio, result)

# Worker uploads result
await http_client.post(
    f"{broker_url}/files/{job_id}/result",
    files={
        "result": json.dumps(result),
        "srt": generate_srt(result),
        "txt": generate_txt(result),
    }
)

# Worker returns normally → PGQueuer marks job successful
```
