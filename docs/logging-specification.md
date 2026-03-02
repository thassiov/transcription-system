# Logging Specification

## Philosophy

Every log message should answer:
1. **When** - Timestamp with timezone
2. **What** - Clear action/event description
3. **Who** - Which component, which job, which file
4. **Where** - Host, worker ID, stage in pipeline
5. **How much** - Resources consumed, sizes, durations
6. **Context** - Enough to debug without external lookups

---

## Common Fields (All Log Messages)

Every log message includes these base fields:

```json
{
  "ts": "2026-03-02T14:30:00.123456Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Human-readable message"
}
```

| Field | Description |
|-------|-------------|
| `ts` | ISO 8601 timestamp with microseconds and timezone |
| `level` | DEBUG, INFO, WARNING, ERROR |
| `logger` | Python logger name (module path) |
| `host` | Machine hostname |
| `component` | `worker` or `orchestrator` |
| `version` | Application version |
| `msg` | Human-readable summary |

---

## Worker Log Events

### Startup / Shutdown

```json
{
  "ts": "2026-03-02T14:00:00.000000Z",
  "level": "INFO",
  "logger": "worker.main",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Worker starting",
  "event": "worker_start",
  "worker_id": "worker-gaming-pc-1",
  "pid": 12345,
  "python_version": "3.11.5",
  "torch_version": "2.5.1",
  "whisperx_version": "3.1.1",
  "cuda_version": "11.8",
  "gpu": {
    "name": "NVIDIA GeForce GTX 1650",
    "vram_total_mb": 4096,
    "vram_free_mb": 3800,
    "cuda_device": 0,
    "driver_version": "535.104.05"
  },
  "config": {
    "model": "small",
    "batch_size": 4,
    "compute_type": "float16",
    "model_ttl_seconds": 300,
    "diarization_enabled": true
  },
  "celery": {
    "broker": "postgresql://postgres.grid.local:5432/transcription",
    "concurrency": 1,
    "prefetch_multiplier": 1
  }
}
```

```json
{
  "ts": "2026-03-02T22:00:00.000000Z",
  "level": "INFO",
  "logger": "worker.main",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Worker shutting down",
  "event": "worker_stop",
  "worker_id": "worker-gaming-pc-1",
  "uptime_seconds": 28800,
  "jobs_completed": 23,
  "jobs_failed": 1,
  "total_audio_seconds": 42300.5,
  "total_processing_seconds": 5280.3,
  "shutdown_reason": "SIGTERM"
}
```

### Job Lifecycle

#### Job Received

```json
{
  "ts": "2026-03-02T14:30:00.123456Z",
  "level": "INFO",
  "logger": "worker.tasks",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Job received",
  "event": "job_received",
  "worker_id": "worker-gaming-pc-1",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "celery_task_id": "abc123def456",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "path": "/storage/transcription/processing/standup-2026-03-02.mkv",
    "size_bytes": 524288000,
    "size_mb": 500.0,
    "duration_seconds": 1847.5,
    "duration_human": "30m 47s",
    "checksum_sha256": "a1b2c3d4..."
  },
  "options": {
    "diarize": true,
    "language": "auto",
    "mode": "batch",
    "priority": 0
  },
  "queue_wait_seconds": 45.2,
  "retry_count": 0,
  "gpu": {
    "vram_free_mb": 3500,
    "vram_used_mb": 596
  }
}
```

#### Stage: Loading Audio

```json
{
  "ts": "2026-03-02T14:30:01.500000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Loading audio file",
  "event": "stage_start",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "loading",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "size_bytes": 524288000
  },
  "gpu": {
    "vram_free_mb": 3500,
    "vram_used_mb": 596
  }
}
```

```json
{
  "ts": "2026-03-02T14:30:05.200000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Audio loaded",
  "event": "stage_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "loading",
  "stage_duration_seconds": 3.7,
  "audio": {
    "duration_seconds": 1847.5,
    "duration_human": "30m 47s",
    "sample_rate": 16000,
    "channels": 1,
    "samples": 29560000
  },
  "gpu": {
    "vram_free_mb": 3200,
    "vram_used_mb": 896
  },
  "memory": {
    "rss_mb": 1200,
    "audio_array_mb": 112
  }
}
```

#### Stage: Loading Model (if not cached)

```json
{
  "ts": "2026-03-02T14:30:05.300000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Loading Whisper model",
  "event": "model_load_start",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "model": {
    "name": "small",
    "compute_type": "float16",
    "device": "cuda:0",
    "cached": false,
    "last_used_seconds_ago": null
  },
  "gpu": {
    "vram_free_mb": 3200,
    "vram_used_mb": 896
  }
}
```

```json
{
  "ts": "2026-03-02T14:30:35.100000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Whisper model loaded",
  "event": "model_load_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "model": {
    "name": "small",
    "compute_type": "float16",
    "device": "cuda:0",
    "load_time_seconds": 29.8
  },
  "gpu": {
    "vram_free_mb": 1800,
    "vram_used_mb": 2296,
    "model_vram_mb": 1400
  }
}
```

#### Stage: Transcribing

```json
{
  "ts": "2026-03-02T14:30:35.200000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Starting transcription",
  "event": "stage_start",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "audio": {
    "duration_seconds": 1847.5
  },
  "model": {
    "name": "small",
    "batch_size": 4
  },
  "expected_batches": 462,
  "gpu": {
    "vram_free_mb": 1800,
    "vram_used_mb": 2296
  }
}
```

**Progress during transcription** (emitted every N batches or every 30 seconds):

```json
{
  "ts": "2026-03-02T14:31:05.500000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Transcription progress: 10.0%",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "progress": {
    "percent": 10.0,
    "batches_completed": 46,
    "batches_total": 462,
    "audio_seconds_processed": 184.8,
    "audio_seconds_total": 1847.5,
    "elapsed_seconds": 30.3,
    "eta_seconds": 272.7,
    "eta_human": "4m 33s"
  },
  "performance": {
    "current_rtf": 6.1,
    "avg_batch_time_ms": 658
  },
  "gpu": {
    "vram_used_mb": 2800,
    "vram_peak_mb": 2850
  }
}
```

```json
{
  "ts": "2026-03-02T14:32:05.500000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Transcription progress: 32.5%",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "progress": {
    "percent": 32.5,
    "batches_completed": 150,
    "batches_total": 462,
    "audio_seconds_processed": 600.4,
    "audio_seconds_total": 1847.5,
    "elapsed_seconds": 90.3,
    "eta_seconds": 187.3,
    "eta_human": "3m 7s"
  },
  "performance": {
    "current_rtf": 6.6,
    "avg_batch_time_ms": 602
  },
  "gpu": {
    "vram_used_mb": 2850,
    "vram_peak_mb": 2900
  }
}
```

**Stage complete:**

```json
{
  "ts": "2026-03-02T14:33:45.500000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Transcription complete",
  "event": "stage_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "stage_duration_seconds": 190.3,
  "result": {
    "language_detected": "en",
    "language_confidence": 0.98,
    "segments_raw": 245
  },
  "performance": {
    "audio_seconds": 1847.5,
    "processing_seconds": 190.3,
    "rtf": 9.7,
    "batches_processed": 462
  },
  "gpu": {
    "vram_free_mb": 1200,
    "vram_used_mb": 2896,
    "vram_peak_mb": 3100
  }
}
```

#### Stage: Aligning

```json
{
  "ts": "2026-03-02T14:33:45.600000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Starting alignment",
  "event": "stage_start",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "aligning",
  "language": "en",
  "segments_to_align": 245,
  "gpu": {
    "vram_free_mb": 1200,
    "vram_used_mb": 2896
  }
}
```

**Progress during alignment** (per-segment, logged every N segments or every 10 seconds):

```json
{
  "ts": "2026-03-02T14:33:55.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Alignment progress: 25.3%",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "aligning",
  "progress": {
    "percent": 25.3,
    "segments_completed": 62,
    "segments_total": 245,
    "segments_skipped": 1,
    "words_aligned": 1130,
    "elapsed_seconds": 9.4,
    "eta_seconds": 27.8,
    "eta_human": "28s"
  },
  "last_segment": {
    "index": 62,
    "start": 456.2,
    "end": 462.8,
    "words": 18
  },
  "gpu": {
    "vram_used_mb": 2700
  }
}
```

**Stage complete:**

```json
{
  "ts": "2026-03-02T14:34:15.200000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Alignment complete",
  "event": "stage_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "aligning",
  "stage_duration_seconds": 29.6,
  "result": {
    "segments_aligned": 243,
    "segments_skipped": 2,
    "words_total": 4521
  },
  "gpu": {
    "vram_free_mb": 1400,
    "vram_used_mb": 2696
  }
}
```

#### Stage: Diarizing

```json
{
  "ts": "2026-03-02T14:34:15.300000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Starting diarization",
  "event": "stage_start",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "audio_duration_seconds": 1847.5,
  "diarization_model": "pyannote/speaker-diarization-3.1",
  "gpu": {
    "vram_free_mb": 1400,
    "vram_used_mb": 2696
  }
}
```

**Progress during diarization** (pyannote provides step-based hooks, not percentage):

```json
{
  "ts": "2026-03-02T14:34:35.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Diarization progress: segmentation",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "progress": {
    "step": "segmentation",
    "step_index": 1,
    "steps_total": 4,
    "percent_estimate": 25.0,
    "description": "Voice activity detection and speaker segmentation"
  },
  "elapsed_seconds": 19.7,
  "gpu": {
    "vram_used_mb": 2600
  }
}
```

```json
{
  "ts": "2026-03-02T14:35:00.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Diarization progress: embeddings",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "progress": {
    "step": "embeddings",
    "step_index": 2,
    "steps_total": 4,
    "percent_estimate": 50.0,
    "description": "Extracting speaker embeddings"
  },
  "elapsed_seconds": 44.7,
  "gpu": {
    "vram_used_mb": 2700
  }
}
```

```json
{
  "ts": "2026-03-02T14:35:25.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Diarization progress: clustering",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "progress": {
    "step": "clustering",
    "step_index": 3,
    "steps_total": 4,
    "percent_estimate": 75.0,
    "description": "Clustering speaker embeddings"
  },
  "elapsed_seconds": 69.7,
  "gpu": {
    "vram_used_mb": 2650
  }
}
```

```json
{
  "ts": "2026-03-02T14:35:40.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Diarization progress: assignment",
  "event": "stage_progress",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "progress": {
    "step": "assignment",
    "step_index": 4,
    "steps_total": 4,
    "percent_estimate": 90.0,
    "description": "Assigning speakers to segments"
  },
  "elapsed_seconds": 84.7,
  "gpu": {
    "vram_used_mb": 2550
  }
}
```

**Stage complete:**

```json
{
  "ts": "2026-03-02T14:35:45.100000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Diarization complete",
  "event": "stage_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "diarizing",
  "stage_duration_seconds": 89.8,
  "result": {
    "speakers_detected": 3,
    "speaker_ids": ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02"],
    "segments_with_speaker": 241,
    "segments_unknown_speaker": 2
  },
  "gpu": {
    "vram_free_mb": 1600,
    "vram_used_mb": 2496
  }
}
```

#### Job Completed

```json
{
  "ts": "2026-03-02T14:35:46.500000Z",
  "level": "INFO",
  "logger": "worker.tasks",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Job completed successfully",
  "event": "job_complete",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "celery_task_id": "abc123def456",
  "worker_id": "worker-gaming-pc-1",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "size_bytes": 524288000,
    "size_mb": 500.0
  },
  "input": {
    "duration_seconds": 1847.5,
    "duration_human": "30m 47s"
  },
  "output": {
    "language": "en",
    "speakers": ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02"],
    "speaker_count": 3,
    "segments": 243,
    "words": 4521,
    "characters": 24350
  },
  "timing": {
    "total_seconds": 346.4,
    "total_human": "5m 46s",
    "queue_wait_seconds": 45.2,
    "stages": {
      "loading": 3.7,
      "model_load": 29.8,
      "transcribing": 190.3,
      "aligning": 29.6,
      "diarizing": 89.8,
      "result_save": 3.2
    }
  },
  "performance": {
    "rtf": 5.3,
    "audio_per_second": 5.3
  },
  "resources": {
    "gpu_vram_peak_mb": 3100,
    "gpu_vram_final_mb": 1600,
    "memory_peak_mb": 2400
  }
}
```

### Error Events

#### Job Failed

```json
{
  "ts": "2026-03-02T14:32:15.500000Z",
  "level": "ERROR",
  "logger": "worker.tasks",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Job failed: CUDA out of memory",
  "event": "job_failed",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "celery_task_id": "abc123def456",
  "worker_id": "worker-gaming-pc-1",
  "file": {
    "name": "large-meeting.mkv",
    "size_bytes": 2147483648,
    "size_mb": 2048.0,
    "duration_seconds": 7200.0
  },
  "failed_at_stage": "transcribing",
  "elapsed_seconds": 120.5,
  "error": {
    "type": "torch.cuda.OutOfMemoryError",
    "message": "CUDA out of memory. Tried to allocate 512.00 MiB",
    "is_oom": true,
    "is_retryable": true
  },
  "retry": {
    "count": 1,
    "max": 5,
    "next_in_seconds": 120,
    "next_at": "2026-03-02T14:34:15.500Z"
  },
  "gpu": {
    "vram_total_mb": 4096,
    "vram_used_mb": 4050,
    "vram_free_mb": 46
  },
  "stack_trace": "Traceback (most recent call last):\n  File \"worker/transcribe.py\", line 298...",
  "recovery_action": "Cleared GPU memory, will retry with smaller batch size"
}
```

#### Database Connection Lost

```json
{
  "ts": "2026-03-02T14:36:00.000000Z",
  "level": "WARNING",
  "logger": "worker.tasks",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Database unreachable, storing result locally",
  "event": "db_connection_lost",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "database": {
    "host": "postgres.grid.local",
    "port": 5432,
    "database": "transcription"
  },
  "error": {
    "type": "psycopg2.OperationalError",
    "message": "connection refused"
  },
  "fallback": {
    "action": "store_locally",
    "path": "/data/pending_results/550e8400-e29b-41d4-a716-446655440000.json",
    "size_bytes": 125000
  },
  "pending_results_count": 3
}
```

#### VRAM Warning

```json
{
  "ts": "2026-03-02T14:31:30.000000Z",
  "level": "WARNING",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "VRAM usage high, clearing cache",
  "event": "vram_warning",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "gpu": {
    "vram_total_mb": 4096,
    "vram_used_mb": 3900,
    "vram_free_mb": 196,
    "usage_percent": 95.2
  },
  "action": "clear_cache",
  "cleared_mb": 800,
  "vram_after_clear_mb": 3100
}
```

### Model Events

#### Model Cached (TTL)

```json
{
  "ts": "2026-03-02T14:40:00.000000Z",
  "level": "DEBUG",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Model kept warm",
  "event": "model_ttl_check",
  "model": {
    "name": "small",
    "loaded_at": "2026-03-02T14:30:35.100Z",
    "last_used_at": "2026-03-02T14:35:46.500Z",
    "idle_seconds": 253.5,
    "ttl_seconds": 300,
    "action": "keep"
  },
  "gpu": {
    "vram_used_by_model_mb": 1400
  }
}
```

#### Model Unloaded

```json
{
  "ts": "2026-03-02T14:45:00.000000Z",
  "level": "INFO",
  "logger": "worker.transcribe",
  "host": "gaming-pc",
  "component": "worker",
  "version": "2.1.0",
  "msg": "Model unloaded (TTL expired)",
  "event": "model_unload",
  "model": {
    "name": "small",
    "loaded_at": "2026-03-02T14:30:35.100Z",
    "last_used_at": "2026-03-02T14:35:46.500Z",
    "idle_seconds": 553.5,
    "ttl_seconds": 300
  },
  "gpu": {
    "vram_before_mb": 2296,
    "vram_after_mb": 896,
    "freed_mb": 1400
  }
}
```

---

## Orchestrator Log Events

### Startup / Shutdown

```json
{
  "ts": "2026-03-02T08:00:00.000000Z",
  "level": "INFO",
  "logger": "orchestrator.main",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Orchestrator starting",
  "event": "orchestrator_start",
  "pid": 1234,
  "config": {
    "config_file": "/etc/transcription/config.yaml",
    "watch_directories": [
      "/storage/transcription/inbox",
      "/storage/obs-recordings"
    ],
    "poll_interval_seconds": 30,
    "stable_seconds": 10
  },
  "database": {
    "host": "postgres.grid.local",
    "port": 5432,
    "database": "transcription",
    "connected": true
  },
  "celery": {
    "broker": "postgresql://...",
    "connected": true
  },
  "dashboard": {
    "enabled": true,
    "port": 8080
  },
  "initial_state": {
    "pending_jobs": 5,
    "processing_jobs": 1,
    "watched_files": 12
  }
}
```

### File Discovery

#### File Discovered

```json
{
  "ts": "2026-03-02T14:29:00.000000Z",
  "level": "INFO",
  "logger": "orchestrator.watcher",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "New file discovered",
  "event": "file_discovered",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "path": "/storage/obs-recordings/standup-2026-03-02.mkv",
    "size_bytes": 524288000,
    "size_mb": 500.0,
    "extension": ".mkv",
    "created_at": "2026-03-02T14:28:30.000Z",
    "modified_at": "2026-03-02T14:28:55.000Z"
  },
  "source_directory": "/storage/obs-recordings",
  "source_type": "obs"
}
```

#### File Stability Check

```json
{
  "ts": "2026-03-02T14:29:10.000000Z",
  "level": "DEBUG",
  "logger": "orchestrator.watcher",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "File stability check passed",
  "event": "file_stable",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "path": "/storage/obs-recordings/standup-2026-03-02.mkv",
    "size_bytes": 524288000
  },
  "check": {
    "wait_seconds": 10,
    "size_before": 524288000,
    "size_after": 524288000,
    "mtime_before": "2026-03-02T14:28:55.000Z",
    "mtime_after": "2026-03-02T14:28:55.000Z",
    "stable": true
  }
}
```

#### File Skipped (Duplicate)

```json
{
  "ts": "2026-03-02T14:29:15.000000Z",
  "level": "INFO",
  "logger": "orchestrator.watcher",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "File skipped: duplicate checksum",
  "event": "file_skipped",
  "reason": "duplicate",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "path": "/storage/obs-recordings/standup-2026-03-02.mkv",
    "size_bytes": 524288000,
    "checksum_sha256": "a1b2c3d4..."
  },
  "existing_job": {
    "job_id": "550e8400-e29b-41d4-a716-446655440000",
    "status": "completed",
    "completed_at": "2026-03-01T10:00:00.000Z"
  }
}
```

### Job Lifecycle

#### Job Created

```json
{
  "ts": "2026-03-02T14:29:15.000000Z",
  "level": "INFO",
  "logger": "orchestrator.jobs",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Job created",
  "event": "job_created",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "original_path": "/storage/obs-recordings/standup-2026-03-02.mkv",
    "processing_path": "/storage/transcription/processing/standup-2026-03-02.mkv",
    "size_bytes": 524288000,
    "size_mb": 500.0,
    "duration_seconds": 1847.5,
    "duration_human": "30m 47s",
    "checksum_sha256": "a1b2c3d4..."
  },
  "options": {
    "diarize": true,
    "language": "auto",
    "mode": "batch",
    "priority": 0,
    "output_formats": ["json", "srt", "txt"]
  },
  "queue": {
    "position": 3,
    "pending_count": 5,
    "estimated_wait_minutes": 45
  }
}
```

#### Job Dispatched to Queue

```json
{
  "ts": "2026-03-02T14:29:15.500000Z",
  "level": "INFO",
  "logger": "orchestrator.jobs",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Job dispatched to worker queue",
  "event": "job_dispatched",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "celery_task_id": "abc123def456",
  "file": {
    "name": "standup-2026-03-02.mkv",
    "size_mb": 500.0
  },
  "queue": {
    "name": "transcription",
    "pending_count": 5
  }
}
```

#### Job Status Update (from Worker)

```json
{
  "ts": "2026-03-02T14:30:35.200000Z",
  "level": "DEBUG",
  "logger": "orchestrator.jobs",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Job status updated",
  "event": "job_status_update",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "previous_status": "queued",
  "new_status": "processing",
  "stage": "transcribing",
  "worker_id": "worker-gaming-pc-1",
  "elapsed_seconds": 5.2
}
```

#### Job Completed (Result Received)

```json
{
  "ts": "2026-03-02T14:35:50.000000Z",
  "level": "INFO",
  "logger": "orchestrator.jobs",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Job completed, organizing output",
  "event": "job_result_received",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "file": {
    "name": "standup-2026-03-02.mkv"
  },
  "result": {
    "language": "en",
    "speakers": 3,
    "segments": 243,
    "words": 4521,
    "duration_seconds": 1847.5,
    "processing_seconds": 346.4,
    "rtf": 5.3
  },
  "worker_id": "worker-gaming-pc-1"
}
```

#### Output Organized

```json
{
  "ts": "2026-03-02T14:35:55.000000Z",
  "level": "INFO",
  "logger": "orchestrator.formatter",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Output files organized",
  "event": "output_organized",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "source": {
    "name": "standup-2026-03-02.mkv",
    "processing_path": "/storage/transcription/processing/standup-2026-03-02.mkv"
  },
  "output": {
    "directory": "/storage/transcription/completed/2026-03-02/standup-2026-03-02",
    "files": [
      {"format": "source", "path": "standup-2026-03-02.mkv", "size_bytes": 524288000},
      {"format": "json", "path": "standup-2026-03-02.json", "size_bytes": 125000},
      {"format": "srt", "path": "standup-2026-03-02.srt", "size_bytes": 45000},
      {"format": "txt", "path": "standup-2026-03-02.txt", "size_bytes": 28000}
    ],
    "total_output_bytes": 524486000
  },
  "storage": {
    "completed_dir_size_gb": 45.2,
    "available_gb": 850.0
  }
}
```

### Error Events

#### Worker Offline

```json
{
  "ts": "2026-03-02T15:00:00.000000Z",
  "level": "WARNING",
  "logger": "orchestrator.monitor",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Worker offline",
  "event": "worker_offline",
  "worker_id": "worker-gaming-pc-1",
  "last_heartbeat": "2026-03-02T14:57:30.000Z",
  "offline_seconds": 150,
  "active_job": {
    "job_id": "550e8400-e29b-41d4-a716-446655440000",
    "file": "standup-2026-03-02.mkv",
    "started_at": "2026-03-02T14:55:00.000Z",
    "elapsed_seconds": 300
  },
  "action": "monitoring",
  "requeue_threshold_seconds": 600
}
```

#### Job Permanently Failed

```json
{
  "ts": "2026-03-02T16:00:00.000000Z",
  "level": "ERROR",
  "logger": "orchestrator.jobs",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Job permanently failed after max retries",
  "event": "job_permanently_failed",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "file": {
    "name": "corrupted-video.mkv",
    "path": "/storage/transcription/failed/corrupted-video.mkv",
    "size_bytes": 1048576,
    "size_mb": 1.0
  },
  "retry_history": [
    {"attempt": 1, "at": "2026-03-02T14:00:00Z", "error": "Audio decode failed"},
    {"attempt": 2, "at": "2026-03-02T14:05:00Z", "error": "Audio decode failed"},
    {"attempt": 3, "at": "2026-03-02T14:15:00Z", "error": "Audio decode failed"},
    {"attempt": 4, "at": "2026-03-02T14:35:00Z", "error": "Audio decode failed"},
    {"attempt": 5, "at": "2026-03-02T15:15:00Z", "error": "Audio decode failed"}
  ],
  "final_error": "Audio decode failed: Invalid data found when processing input",
  "action": "moved_to_failed_directory"
}
```

### Scan Cycle

```json
{
  "ts": "2026-03-02T14:30:00.000000Z",
  "level": "DEBUG",
  "logger": "orchestrator.watcher",
  "host": "orchestrator",
  "component": "orchestrator",
  "version": "2.1.0",
  "msg": "Directory scan complete",
  "event": "scan_complete",
  "scan": {
    "duration_ms": 150,
    "directories_scanned": 2,
    "files_found": 45,
    "files_eligible": 3,
    "files_skipped": {
      "already_processed": 38,
      "in_flight": 1,
      "in_backoff": 2,
      "wrong_extension": 1
    }
  },
  "queue": {
    "pending": 5,
    "processing": 1
  },
  "workers": {
    "online": 1,
    "offline": 0
  }
}
```

---

## Summary: Field Coverage by Event Type

| Event Type | Job Info | File Info | Timing | Resources | Error Info | Queue Info |
|------------|----------|-----------|--------|-----------|------------|------------|
| worker_start | - | - | - | GPU, Config | - | Celery |
| job_received | Full | Full | Queue wait | GPU | - | - |
| stage_start | ID | Name | - | GPU | - | - |
| stage_complete | ID | - | Stage duration | GPU, Memory | - | - |
| job_complete | Full | Full | All stages | Peak GPU/Mem | - | - |
| job_failed | Full | Full | Elapsed | GPU | Full + Stack | Retry info |
| file_discovered | - | Full | - | - | - | - |
| job_created | Full | Full | - | - | - | Position |
| job_dispatched | Full | Name | - | - | - | Pending count |
| output_organized | Full | Full + Outputs | - | Storage | - | - |
| scan_complete | - | Counts | Duration | - | - | State |

---

## Implementation

### Python Logger Setup

```python
import json
import logging
from datetime import datetime
from typing import Any

class StructuredLogger(logging.Logger):
    def __init__(self, name: str, level: int = logging.NOTSET):
        super().__init__(name, level)
        self._context: dict[str, Any] = {}
    
    def with_context(self, **kwargs) -> "StructuredLogger":
        """Return logger with additional context fields."""
        new_logger = StructuredLogger(self.name, self.level)
        new_logger._context = {**self._context, **kwargs}
        new_logger.handlers = self.handlers
        return new_logger
    
    def _log_structured(self, level: int, msg: str, event: str, **kwargs):
        record = {
            "ts": datetime.utcnow().isoformat() + "Z",
            "level": logging.getLevelName(level),
            "logger": self.name,
            "msg": msg,
            "event": event,
            **self._context,
            **kwargs
        }
        super().log(level, json.dumps(record, default=str))
    
    def info_event(self, msg: str, event: str, **kwargs):
        self._log_structured(logging.INFO, msg, event, **kwargs)
    
    def error_event(self, msg: str, event: str, **kwargs):
        self._log_structured(logging.ERROR, msg, event, **kwargs)
    
    # ... etc


# Usage
logger = StructuredLogger("worker.transcribe")
job_logger = logger.with_context(
    job_id="550e8400...",
    worker_id="worker-gaming-pc-1"
)

job_logger.info_event(
    "Transcription complete",
    "job_complete",
    file={"name": "meeting.mkv", "size_mb": 500},
    timing={"total_seconds": 346.4},
    output={"language": "en", "speakers": 3}
)
```
