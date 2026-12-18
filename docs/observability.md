# Observability

## Overview

Echo integrates with the grid.local observability stack:
- **Prometheus** at `prometheus.grid.local`
- **Grafana** at `grafana.grid.local`
- **Loki** for log aggregation

---

## Metrics

### Broker Metrics (`/metrics` on port 8080)

```prometheus
# Job counts
echo_jobs_total{status="completed"} 142
echo_jobs_total{status="failed"} 3
echo_jobs_total{status="queued"} 5

# Upload metrics
echo_upload_duration_seconds_bucket{le="1"} 45
echo_upload_duration_seconds_bucket{le="5"} 120
echo_upload_bytes_total 5368709120

# Active processing
echo_active_jobs 1

# Database
echo_db_pool_size 10
echo_db_pool_used 3
```

### Worker Metrics (`/metrics` on port 9001)

```prometheus
# Transcription counts
echo_transcriptions_total{status="success"} 142
echo_transcriptions_total{status="failed"} 3

# Processing time
echo_transcription_duration_seconds_bucket{le="60"} 5
echo_transcription_duration_seconds_bucket{le="300"} 45
echo_transcription_duration_seconds_bucket{le="1800"} 120

# Audio processed
echo_audio_seconds_total 86400.00

# Current state
echo_jobs_in_progress 1

# Speaches status
echo_speaches_healthy 1
echo_speaches_models_ready 1
```

---

## Logging

### Structured JSON Logs

All components emit JSON logs:

```json
{
  "timestamp": "2026-03-07T14:30:00.123Z",
  "level": "info",
  "logger": "broker.routes.upload",
  "message": "File uploaded",
  "file_id": "abc-123",
  "original_name": "meeting.mp4",
  "size_bytes": 104857600
}
```

### Log Levels

| Level | Use |
|-------|-----|
| `debug` | Detailed processing steps |
| `info` | Job lifecycle, stage changes |
| `warning` | Retries, degraded states |
| `error` | Failures with stack trace |

### Key Log Events

**Broker:**
```
info  File uploaded: {file_id, original_name, size_bytes}
info  Job created: {job_id, file_id}
info  Progress update: {job_id, stage, percent}
info  Job completed: {job_id, processing_time}
error Job failed: {job_id, error}
```

**Worker:**
```
info  Job started: {job_id, file_id}
info  Downloading source: {file_id, size_bytes}
info  Transcribing: {job_id, language}
info  Diarizing: {job_id, phase, percent}
info  Job completed: {job_id, duration, segments, speakers}
error Transcription failed: {job_id, error}
```

---

## Prometheus Scrape Config

```yaml
# prometheus.yml
scrape_configs:
  - job_name: 'echo-broker'
    static_configs:
      - targets: ['echo.grid.local:8080']
    relabel_configs:
      - source_labels: [__address__]
        target_label: instance
        replacement: 'echo-broker'

  - job_name: 'echo-worker'
    static_configs:
      - targets: ['windows-pc.grid.local:9091']   # the worker's metrics port 9090, published on 9091 on windows-pc
    relabel_configs:
      - source_labels: [__address__]
        target_label: instance
        replacement: 'echo-worker'
```

---

## Grafana Dashboard

### Overview Panel

| Panel | Query | Type |
|-------|-------|------|
| Jobs Completed (24h) | `increase(echo_jobs_total{status="completed"}[24h])` | Stat |
| Jobs Failed (24h) | `increase(echo_jobs_total{status="failed"}[24h])` | Stat |
| Queue Depth | `echo_jobs_total{status="queued"}` | Stat |
| Success Rate | `rate(echo_jobs_total{status="completed"}[1h]) / rate(echo_jobs_total[1h])` | Gauge |

### Worker Performance

| Panel | Query | Type |
|-------|-------|------|
| Processing Time (p95) | `histogram_quantile(0.95, echo_transcription_duration_seconds_bucket)` | Time series |
| Audio Processed (24h) | `increase(echo_audio_seconds_total[24h]) / 3600` | Stat (hours) |
| Speaches Health | `echo_speaches_healthy` | State timeline |

---

## Alerting Rules

```yaml
groups:
  - name: echo
    rules:
      - alert: EchoWorkerDown
        expr: up{job="echo-worker"} == 0
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Echo worker is down"

      - alert: EchoHighFailureRate
        expr: |
          rate(echo_jobs_total{status="failed"}[1h]) / 
          rate(echo_jobs_total[1h]) > 0.1
        for: 15m
        labels:
          severity: warning
        annotations:
          summary: "High job failure rate: {{ $value | humanizePercentage }}"

      - alert: EchoQueueBacklog
        expr: echo_jobs_total{status="queued"} > 10
        for: 30m
        labels:
          severity: warning
        annotations:
          summary: "{{ $value }} jobs queued for over 30 minutes"

      - alert: EchoSpeachesUnhealthy
        expr: echo_speaches_healthy == 0
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Speaches service is unhealthy"
```

---

## Loki Queries

```logql
# All errors
{job="echo"} | json | level="error"

# Failed jobs
{job="echo"} | json | message="Job failed" | line_format "{{.job_id}}: {{.error}}"

# Slow transcriptions (>10 min)
{job="echo", component="worker"} | json | message="Job completed" | duration > 600

# Progress updates for job
{job="echo"} | json | job_id="123"

# Speaches errors
{job="echo", component="worker"} | json | logger=~".*speaches.*" | level="error"
```

---

## Health Endpoints

### Broker Health

```bash
curl http://echo.grid.local:8080/health
```

```json
{
  "status": "healthy",
  "database": "connected",
  "storage": "available",
  "progress_listener": "running"
}
```

### Worker Health

```bash
curl http://windows-pc.grid.local:9091/health
```

```json
{
  "status": "healthy",
  "speaches": {
    "status": "ready",
    "models_downloaded": true
  },
  "broker": "connected"
}
```

---

## Summary

| Component | Metrics | Logs | Health |
|-----------|---------|------|--------|
| Broker | `:8080/metrics` | JSON to stdout | `:8080/health` |
| Worker | `:9001/metrics` | JSON to stdout | `:9001/health` |
