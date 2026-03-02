# Observability Strategy

## Overview

The transcription system integrates with the existing grid.local observability stack:
- **Prometheus** at `10.0.0.12` (prometheus.grid.local)
- **Grafana** at `10.0.0.14` (grafana.grid.local)
- **Loki** for log aggregation
- **Alloy** for metrics/logs collection

---

## What Celery + Flower Gives Us

### Flower Prometheus Metrics (`/metrics` on port 5555)

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `flower_events_total` | Counter | task, type, worker | Task events (started, succeeded, failed, etc.) |
| `flower_task_prefetch_time_seconds` | Gauge | task, worker | Time task waited in worker queue |
| `flower_worker_prefetched_tasks` | Gauge | task, worker | Tasks queued at worker |
| `flower_task_runtime_seconds` | Histogram | task, worker | Task execution duration |
| `flower_worker_online` | Gauge | worker | Worker online status (1/0) |
| `flower_worker_number_of_currently_executing_tasks` | Gauge | worker | Active tasks per worker |

### Celery Task Events

When running with `-E` (events enabled), Celery emits:

| Event | When |
|-------|------|
| `task-sent` | Task dispatched to queue |
| `task-received` | Worker received task |
| `task-started` | Worker began execution |
| `task-succeeded` | Task completed successfully |
| `task-failed` | Task raised exception |
| `task-rejected` | Task rejected (won't retry) |
| `task-revoked` | Task cancelled |
| `task-retried` | Task scheduled for retry |

### Worker Events

| Event | When |
|-------|------|
| `worker-online` | Worker connected |
| `worker-heartbeat` | Periodic heartbeat |
| `worker-offline` | Worker disconnected |

---

## Custom Metrics (Our Application)

Beyond Flower's metrics, we add transcription-specific metrics:

### Worker Metrics (`/metrics` on port 9000)

```prometheus
# Transcription counts
whisper_transcriptions_total{worker="gaming-pc"} 142
whisper_transcriptions_failed_total{worker="gaming-pc"} 3

# Processing time
whisper_audio_seconds_total 86400.00
whisper_processing_seconds_total 10800.00
whisper_task_runtime_seconds_bucket{le="60"} 5
whisper_task_runtime_seconds_bucket{le="300"} 45
whisper_task_runtime_seconds_bucket{le="1800"} 120
whisper_task_runtime_seconds_bucket{le="3600"} 140
whisper_task_runtime_seconds_bucket{le="+Inf"} 142

# Current state
whisper_currently_processing 1
whisper_current_stage{stage="transcribing"} 1

# GPU metrics
whisper_vram_total_bytes 4294967296
whisper_vram_used_bytes 3221225472
whisper_gpu_utilization_percent 85

# Queue (from PostgreSQL)
whisper_jobs_pending 5
whisper_jobs_processing 1
whisper_jobs_completed_24h 23
whisper_jobs_failed_24h 1
whisper_queue_duration_seconds 18000  # Total audio seconds in queue
```

### Orchestrator Metrics (`/metrics` on port 8080)

```prometheus
# File discovery
orchestrator_files_discovered_total 156
orchestrator_files_queued 5
orchestrator_queue_bytes_total 5368709120
orchestrator_queue_duration_seconds 18000

# Processing
orchestrator_jobs_submitted_total 150
orchestrator_jobs_completed_total 142
orchestrator_jobs_failed_total 3

# Current state
orchestrator_currently_processing 1
orchestrator_current_file_duration_seconds 3600
```

---

## Logging Strategy

### Structured JSON Logs (for Loki)

All components emit JSON logs for Loki ingestion:

```json
{
  "ts": "2026-03-02T14:30:00.123Z",
  "level": "INFO",
  "logger": "worker.tasks",
  "msg": "Transcription complete",
  "job_id": "abc-123",
  "file": "meeting.mp4",
  "duration": 3600.5,
  "processing_time": 450.2,
  "rtf": 8.0,
  "language": "en",
  "speakers": 3
}
```

### Log Levels

| Level | Use |
|-------|-----|
| `DEBUG` | Detailed processing steps, model loading |
| `INFO` | Job lifecycle (started, completed), stage changes |
| `WARNING` | Retries, degraded states, missing optional features |
| `ERROR` | Failures, exceptions (with full stack trace) |

### Key Log Events

**Worker:**
```
INFO  Job started: {job_id, file, size_mb}
INFO  Stage: loading
INFO  Audio loaded: {duration_seconds, sample_rate}
INFO  Stage: transcribing
INFO  Stage: aligning
INFO  Stage: diarizing
INFO  Transcription complete: {job_id, duration, processing_time, rtf, segments, speakers}
ERROR Transcription failed: {job_id, file, error, stack_trace}
WARN  VRAM low, clearing cache: {vram_free_mb}
WARN  Result stored locally (DB unreachable): {job_id, path}
INFO  Synced pending result: {job_id}
```

**Orchestrator:**
```
INFO  File discovered: {path, size_mb, duration_estimate}
INFO  Job created: {job_id, file, priority}
INFO  Job dispatched to queue: {job_id}
INFO  Job completed: {job_id, output_dir}
WARN  File not stable, deferring: {path}
WARN  Duplicate file (checksum exists): {path, existing_job_id}
ERROR Job failed after max retries: {job_id, file, last_error}
```

### Log Labels for Loki

```yaml
# promtail config
scrape_configs:
  - job_name: transcription-worker
    static_configs:
      - targets: [localhost]
        labels:
          job: transcription
          component: worker
          host: gaming-pc
          __path__: /var/log/transcription-worker/*.log

  - job_name: transcription-orchestrator
    static_configs:
      - targets: [localhost]
        labels:
          job: transcription
          component: orchestrator
          host: orchestrator
          __path__: /var/log/transcription-orchestrator/*.log
```

---

## Prometheus Scrape Config

Add to existing Prometheus configuration:

```yaml
# prometheus.yml
scrape_configs:
  # Flower (Celery monitoring)
  - job_name: 'flower'
    static_configs:
      - targets: ['orchestrator.grid.local:5555']
    relabel_configs:
      - source_labels: [__address__]
        target_label: instance
        replacement: 'transcription-flower'

  # Worker direct metrics
  - job_name: 'transcription-worker'
    static_configs:
      - targets: ['gaming-pc.grid.local:9000']
    relabel_configs:
      - source_labels: [__address__]
        target_label: instance
        replacement: 'transcription-worker'

  # Orchestrator metrics
  - job_name: 'transcription-orchestrator'
    static_configs:
      - targets: ['orchestrator.grid.local:8080']
    relabel_configs:
      - source_labels: [__address__]
        target_label: instance
        replacement: 'transcription-orchestrator'
```

---

## Grafana Dashboards

### Dashboard 1: Transcription Overview

**Panels:**

| Panel | Query | Visualization |
|-------|-------|---------------|
| Jobs Completed (24h) | `increase(whisper_transcriptions_total[24h])` | Stat |
| Jobs Failed (24h) | `increase(whisper_transcriptions_failed_total[24h])` | Stat |
| Queue Depth | `whisper_jobs_pending` | Stat |
| Queue Duration | `whisper_queue_duration_seconds / 3600` | Stat (hours) |
| Success Rate | `rate(whisper_transcriptions_total[1h]) / (rate(whisper_transcriptions_total[1h]) + rate(whisper_transcriptions_failed_total[1h]))` | Gauge |
| Processing Timeline | `whisper_task_runtime_seconds` | Histogram heatmap |
| Worker Status | `flower_worker_online` | State timeline |
| Current Job Progress | Custom (stages) | Progress bar |

### Dashboard 2: Worker Performance

**Panels:**

| Panel | Query | Visualization |
|-------|-------|---------------|
| GPU VRAM Usage | `whisper_vram_used_bytes / whisper_vram_total_bytes` | Gauge |
| Real-time Factor | `rate(whisper_audio_seconds_total[5m]) / rate(whisper_processing_seconds_total[5m])` | Time series |
| Task Duration Distribution | `histogram_quantile(0.95, whisper_task_runtime_seconds_bucket)` | Time series |
| Audio Processed | `increase(whisper_audio_seconds_total[24h]) / 3600` | Stat (hours) |
| Current Stage | `whisper_current_stage` | State timeline |
| Prefetch Time | `flower_task_prefetch_time_seconds` | Time series |

### Dashboard 3: Queue & Jobs

**Panels:**

| Panel | Query | Visualization |
|-------|-------|---------------|
| Queue Depth Over Time | `whisper_jobs_pending` | Time series |
| Job States | Group by status from PostgreSQL | Pie chart |
| Jobs by Priority | From PostgreSQL | Bar chart |
| Recent Failures | Loki query | Logs panel |
| Retry Distribution | From PostgreSQL | Bar chart |

---

## Alerting Rules

```yaml
# prometheus-alerts.yaml
groups:
  - name: transcription
    rules:
      # Worker offline
      - alert: TranscriptionWorkerOffline
        expr: flower_worker_online == 0
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Transcription worker offline"
          description: "Worker {{ $labels.worker }} has been offline for 5 minutes"

      # High failure rate
      - alert: TranscriptionHighFailureRate
        expr: |
          rate(whisper_transcriptions_failed_total[1h]) / 
          (rate(whisper_transcriptions_total[1h]) + rate(whisper_transcriptions_failed_total[1h])) > 0.1
        for: 15m
        labels:
          severity: warning
        annotations:
          summary: "High transcription failure rate"
          description: "Failure rate is {{ $value | humanizePercentage }} over the last hour"

      # Queue backing up
      - alert: TranscriptionQueueBacklog
        expr: whisper_jobs_pending > 10
        for: 30m
        labels:
          severity: warning
        annotations:
          summary: "Transcription queue backlog"
          description: "{{ $value }} jobs pending for over 30 minutes"

      # GPU VRAM low
      - alert: TranscriptionVRAMLow
        expr: (whisper_vram_used_bytes / whisper_vram_total_bytes) > 0.95
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "GPU VRAM critically low"
          description: "VRAM usage at {{ $value | humanizePercentage }}"

      # Job stuck
      - alert: TranscriptionJobStuck
        expr: |
          (time() - whisper_job_started_timestamp) > 7200 
          and whisper_currently_processing == 1
        labels:
          severity: critical
        annotations:
          summary: "Transcription job stuck"
          description: "Job has been processing for over 2 hours"

      # No jobs processed
      - alert: TranscriptionNoActivity
        expr: |
          increase(whisper_transcriptions_total[6h]) == 0 
          and whisper_jobs_pending > 0
        labels:
          severity: warning
        annotations:
          summary: "No transcriptions completed"
          description: "No jobs completed in 6 hours despite {{ $value }} pending"
```

---

## Loki Queries

### Useful LogQL queries:

```logql
# All errors in last hour
{job="transcription"} |= "ERROR" | json

# Failed jobs with details
{job="transcription", component="worker"} | json | level="ERROR" | line_format "{{.job_id}}: {{.error}}"

# Job lifecycle for specific file
{job="transcription"} | json | file="meeting.mp4"

# Slow jobs (RTF < 5)
{job="transcription", component="worker"} | json | msg="Transcription complete" | rtf < 5

# VRAM warnings
{job="transcription", component="worker"} |= "VRAM"

# Retry events
{job="transcription"} |= "retry" | json

# Stage transitions for debugging
{job="transcription", component="worker"} | json | msg=~"Stage:.*"
```

---

## Integration with Existing Stack

### Alloy Configuration

If using Alloy for collection, add:

```river
// alloy config for transcription
prometheus.scrape "transcription_flower" {
  targets = [
    {"__address__" = "orchestrator.grid.local:5555"},
  ]
  forward_to = [prometheus.remote_write.default.receiver]
  job_name = "flower"
}

prometheus.scrape "transcription_worker" {
  targets = [
    {"__address__" = "gaming-pc.grid.local:9000"},
  ]
  forward_to = [prometheus.remote_write.default.receiver]
  job_name = "transcription-worker"
}

loki.source.file "transcription_logs" {
  targets = [
    {__path__ = "/var/log/transcription-*.log", job = "transcription"},
  ]
  forward_to = [loki.write.default.receiver]
}
```

---

## Summary

| Component | Metrics Port | Log Output | Scrape Job |
|-----------|--------------|------------|------------|
| Flower | 5555 | stdout (JSON) | `flower` |
| Worker | 9000 | `/var/log/transcription-worker/` | `transcription-worker` |
| Orchestrator | 8080 | `/var/log/transcription-orchestrator/` | `transcription-orchestrator` |

**What Celery/Flower gives us for free:**
- Task lifecycle events (sent, started, succeeded, failed, retried)
- Worker online/offline detection
- Task runtime histograms
- Prefetch time tracking
- Ready-made Grafana dashboard

**What we add:**
- GPU-specific metrics (VRAM, utilization)
- Transcription-specific metrics (RTF, audio seconds, language, speakers)
- Queue metrics from PostgreSQL
- Detailed structured logs for debugging
