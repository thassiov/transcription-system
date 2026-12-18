# PGQueuer Features for Transcription System

> Naming note (2026-12-18): the machine called `gaming-pc` in this document is now `windows-pc` (10.0.0.50). Echo is deployed by CI; see [deployment.md](deployment.md).

This document catalogs all PGQueuer features and how they apply to our transcription system.

## Overview

PGQueuer is a PostgreSQL-native job queue that eliminates the need for Redis, RabbitMQ, or any external message broker. It uses PostgreSQL's `LISTEN/NOTIFY` for instant job notifications and `FOR UPDATE SKIP LOCKED` for efficient worker coordination.

**Why PGQueuer fits our use case:**
- We already have PostgreSQL (postgres.grid.local)
- Pull-based model (worker pulls jobs, not orchestrator pushing)
- No additional infrastructure needed
- Built-in features match our requirements

---

## Feature Inventory

### 1. Core Queue Operations

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **Job Enqueueing** | `queries.enqueue(entrypoint, payload, priority)` | Enqueue transcription jobs from any entrypoint |
| **Batch Enqueueing** | Enqueue thousands of jobs in single DB round-trip | Directory watcher finds 50 files, enqueues all at once |
| **Job Claiming** | `FOR UPDATE SKIP LOCKED` prevents conflicts | Worker safely claims next job |
| **LISTEN/NOTIFY** | Instant notification when jobs arrive | Worker wakes immediately, no polling delay |
| **Priority Queue** | Higher priority jobs processed first | Manual uploads could have higher priority than dir-watch |

**Example:**
```python
# Enqueue from REST API
job_ids = await queries.enqueue(
    ["transcribe"],           # entrypoint
    [file_path.encode()],     # payload
    [0],                      # priority
)

# Enqueue with higher priority
job_ids = await queries.enqueue(
    "transcribe",
    file_path.encode(),
    priority=10,  # Higher = more urgent
)
```

---

### 2. Rate Limiting & Concurrency Control

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`requests_per_second`** | Limit job execution rate | Not needed (transcription is slow anyway) |
| **`concurrency_limit`** | Max parallel jobs of same type | Limit to 1 (single GPU) |
| **`serialized_dispatch`** | Process one at a time | Perfect for single-GPU worker |
| **`--max-concurrent-tasks`** | Global limit across all entrypoints | Limit worker to 1 task |

**Example:**
```python
@pgq.entrypoint("transcribe", serialized_dispatch=True)
async def transcribe(job: Job) -> None:
    # Only one transcription at a time
    pass

# Or equivalently:
@pgq.entrypoint("transcribe", concurrency_limit=1)
async def transcribe(job: Job) -> None:
    pass
```

**CLI:**
```bash
pgq run worker:main --max-concurrent-tasks 1
```

---

### 3. Deferred Execution

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`execute_after`** | Schedule job for future time | Retry failed jobs after cooldown |

**Example:**
```python
from datetime import timedelta

# Retry in 5 minutes
await queries.enqueue(
    "transcribe",
    payload=file_path.encode(),
    execute_after=timedelta(minutes=5),
)
```

---

### 4. Completion Tracking

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`CompletionWatcher`** | Wait for job to finish | REST API can return when transcription completes |
| **Live status updates** | Via LISTEN/NOTIFY | Dashboard shows real-time progress |
| **Terminal states** | `successful`, `exception`, `canceled`, `deleted` | Know exactly what happened |

**Example:**
```python
from pgqueuer.completion import CompletionWatcher

# Enqueue and wait for completion
job_ids = await queries.enqueue("transcribe", file_data)

async with CompletionWatcher(driver) as watcher:
    status = await watcher.wait_for(job_ids[0])
    # status: "successful", "exception", "canceled", or "deleted"
```

**Wait for multiple jobs:**
```python
async with CompletionWatcher(driver) as watcher:
    statuses = await asyncio.gather(*[
        watcher.wait_for(job_id) for job_id in job_ids
    ])
```

---

### 5. Job Cancellation

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`mark_job_as_cancelled`** | Cancel queued/running jobs | User cancels long transcription |
| **Cancellation scope** | Worker checks `cancel_called` flag | Stop at stage boundaries |

**Example (broker side):**
```python
await queries.mark_job_as_cancelled([job_id])
```

**Example (worker side):**
```python
@pgq.entrypoint("transcribe")
async def transcribe(job: Job) -> None:
    ctx = pgq.qm.get_context(job.id)
    
    # Check cancellation between stages
    for stage in ["download", "transcribe", "diarize", "upload"]:
        if ctx.cancellation.cancel_called:
            return  # Exit early
        await run_stage(stage, job)
```

---

### 6. Heartbeat Monitoring

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **Automatic heartbeat** | Worker updates timestamp periodically | Detect stalled jobs |
| **Stale job detection** | Query jobs with old heartbeat | Recover from worker crashes |
| **`retry_timer`** | Auto-retry stale jobs | Jobs from crashed workers get re-queued |

**Example:**
```python
pgq = PgQueuer(driver, retry_timer=timedelta(hours=2))
# Jobs not updated for 2 hours are re-queued
```

**SQL to find stale jobs:**
```sql
SELECT id, entrypoint, status, heartbeat
FROM pgqueuer
WHERE status = 'picked'
  AND heartbeat < NOW() - INTERVAL '2 hours';
```

---

### 7. Scheduling (Cron)

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`@pgq.schedule`** | Cron-style recurring tasks | Directory scan every 5 minutes |
| **5-field cron** | `* * * * *` format | Standard cron expressions |
| **Database persistence** | Schedules survive restarts | Reliable scheduling |

**Example:**
```python
@pgq.schedule("scan_directories", "*/5 * * * *")
async def scan_directories(schedule: Schedule) -> None:
    # Find new files in watched directories
    for file in find_new_files():
        await queries.enqueue("transcribe", str(file).encode())
```

| Expression | Meaning |
|------------|---------|
| `*/5 * * * *` | Every 5 minutes |
| `0 * * * *` | Every hour |
| `0 2 * * *` | Daily at 2 AM |

---

### 8. Shared Resources

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`resources` dict** | Shared across all jobs | HTTP client, DB pool, config |
| **Initialized once** | At worker startup | Load models, create connections |
| **Access via context** | `ctx.resources["key"]` | Get shared objects in job |

**Example:**
```python
async def create_worker() -> PgQueuer:
    conn = await asyncpg.connect()
    
    resources = {
        "http_client": httpx.AsyncClient(),
        "speaches_url": "http://speaches:8000",
        "output_dir": Path("/storage/transcriptions"),
    }
    
    pgq = PgQueuer(AsyncpgDriver(conn), resources=resources)
    
    @pgq.entrypoint("transcribe", accepts_context=True)
    async def transcribe(job: Job, ctx: Context) -> None:
        http = ctx.resources["http_client"]
        speaches_url = ctx.resources["speaches_url"]
        # Use shared resources...
    
    return pgq
```

---

### 9. Custom Executors

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`AbstractEntrypointExecutor`** | Custom job execution logic | Wrap transcription with progress reporting |
| **`RetryWithBackoffEntrypointExecutor`** | Built-in retry with exponential backoff | Retry transient failures |

**Example (retry with backoff):**
```python
from pgqueuer.executors import RetryWithBackoffEntrypointExecutor

@pgq.entrypoint(
    "transcribe",
    executor_factory=lambda p: RetryWithBackoffEntrypointExecutor(
        parameters=p,
        max_attempts=3,
        max_delay=timedelta(minutes=5),
        max_time=timedelta(hours=1),
    ),
)
async def transcribe(job: Job) -> None:
    # Automatically retried on failure
    pass
```

---

### 10. Prometheus Metrics

| Feature | Description | Our Use Case |
|---------|-------------|--------------|
| **`collect_metrics()`** | Prometheus-formatted metrics | Grafana dashboards |
| **FastAPI router** | `/metrics` endpoint | Easy integration |
| **Standalone service** | Docker container | Separate metrics service |

**Example (FastAPI):**
```python
from pgqueuer.metrics.fastapi import create_metrics_router

app.include_router(create_metrics_router(queries))
# GET /metrics returns Prometheus format
```

---

### 11. CLI Tools

| Command | Description | Our Use Case |
|---------|-------------|--------------|
| `pgq install` | Create database schema | Initial setup |
| `pgq upgrade` | Migrate schema | Updates |
| `pgq run app:main` | Start worker | Run worker process |
| `pgq dashboard` | Interactive terminal UI | Quick status check |
| `pgq schedules` | List/remove schedules | Manage cron jobs |

**Examples:**
```bash
# Install schema
pgq install

# Install with table prefix
pgq install --prefix transcription_

# Start worker
pgq run worker:main

# Dashboard with 10s refresh
pgq dashboard --interval 10 --tail 25
```

---

### 12. Job Status Lifecycle

```
queued ──► picked ──► successful
              │
              ├──► exception
              │
              └──► canceled

queued ──► deleted (manual cleanup)
```

| Status | Description |
|--------|-------------|
| `queued` | Waiting in queue |
| `picked` | Worker is processing |
| `successful` | Completed successfully |
| `exception` | Failed with error |
| `canceled` | User cancelled |
| `deleted` | Removed without running |

---

## Features We Will Use

### Must Have

| Feature | Why |
|---------|-----|
| **Core Queue** | Fundamental job management |
| **`serialized_dispatch`** | Single GPU = one job at a time |
| **Completion Tracking** | Know when transcription finishes |
| **Heartbeat** | Detect crashed workers |
| **Shared Resources** | HTTP client, config across jobs |
| **CLI `pgq run`** | Start worker easily |

### Nice to Have

| Feature | Why |
|---------|-----|
| **Scheduling** | Directory scan every N minutes |
| **Cancellation** | Stop long-running jobs |
| **Prometheus Metrics** | Grafana integration |
| **Deferred Execution** | Retry with delay |
| **Custom Executors** | Progress reporting wrapper |

### Not Needed

| Feature | Why |
|---------|-----|
| **Rate Limiting** | Transcription is already slow |
| **Batch Enqueueing** | Usually single files |
| **In-Memory Adapter** | We have PostgreSQL |

---

## Architecture with PGQueuer

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              BROKER (LXC)                                    │
│                                                                              │
│   ┌─────────────┐      ┌─────────────┐      ┌─────────────────────────────┐ │
│   │  REST API   │      │  Dashboard  │      │  Directory Watcher          │ │
│   │  /upload    │      │  Web UI     │      │  @pgq.schedule("*/5 * ...")│ │
│   └──────┬──────┘      └──────┬──────┘      └──────────────┬──────────────┘ │
│          │                    │                            │                 │
│          └────────────────────┼────────────────────────────┘                 │
│                               │                                              │
│                               ▼                                              │
│                    ┌─────────────────────┐                                   │
│                    │  queries.enqueue()  │                                   │
│                    └──────────┬──────────┘                                   │
│                               │                                              │
│                               ▼                                              │
│   ┌───────────────────────────────────────────────────────────────────────┐ │
│   │                         PostgreSQL                                     │ │
│   │                                                                        │ │
│   │   pgqueuer table (jobs)                                               │ │
│   │   ┌────────┬────────────┬──────────┬─────────┬───────────────────┐    │ │
│   │   │   id   │ entrypoint │  status  │ payload │     heartbeat     │    │ │
│   │   ├────────┼────────────┼──────────┼─────────┼───────────────────┤    │ │
│   │   │ uuid1  │ transcribe │  queued  │ /path.. │        NULL       │    │ │
│   │   │ uuid2  │ transcribe │  picked  │ /path.. │ 2026-03-05 15:00  │    │ │
│   │   └────────┴────────────┴──────────┴─────────┴───────────────────┘    │ │
│   │                                                                        │ │
│   │   LISTEN/NOTIFY ─────────────────────────────────────────────────────► │ │
│   │                                                                        │ │
│   └───────────────────────────────────────────────────────────────────────┘ │
│                                                                              │
│   File Storage: /files/{job_id}/source.mp4                                  │
│   Results:      /files/{job_id}/outputs/                                    │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
                                    │
                                    │ LISTEN/NOTIFY
                                    │ Worker claims via FOR UPDATE SKIP LOCKED
                                    ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                             WORKER (gaming-pc)                                │
│                                                                               │
│   pgq run worker:main --max-concurrent-tasks 1                               │
│                                                                               │
│   ┌─────────────────────────────────────────────────────────────────────┐    │
│   │  @pgq.entrypoint("transcribe", serialized_dispatch=True)            │    │
│   │                                                                      │    │
│   │  async def transcribe(job: Job, ctx: Context):                       │    │
│   │      file_path = job.payload.decode()                                │    │
│   │                                                                      │    │
│   │      # 1. Download file from broker                                  │    │
│   │      audio = await download_file(file_path)                          │    │
│   │                                                                      │    │
│   │      # 2. Transcribe with Speaches                                   │    │
│   │      result = await speaches.transcribe(audio)                       │    │
│   │                                                                      │    │
│   │      # 3. Diarize with Speaches                                      │    │
│   │      result = await speaches.diarize(audio, result)                  │    │
│   │                                                                      │    │
│   │      # 4. Upload results to broker                                   │    │
│   │      await upload_results(job.id, result)                            │    │
│   │                                                                      │    │
│   └─────────────────────────────────────────────────────────────────────┘    │
│                                                                               │
│   Speaches container (localhost:8000)                                        │
│                                                                               │
└───────────────────────────────────────────────────────────────────────────────┘
```

---

## Migration Path

1. **Install PGQueuer schema** on postgres.grid.local
2. **Create broker service** (Flask/FastAPI) with:
   - REST API for uploads
   - File serving endpoints
   - Result receiving endpoints
   - Dashboard (can reuse existing)
3. **Create worker service** with:
   - PGQueuer worker (`pgq run`)
   - Transcription logic (reuse existing)
   - File download/upload helpers
4. **Deploy and test**
5. **Remove old orchestrator code**

---

## References

- [PGQueuer GitHub](https://github.com/janbjorge/pgqueuer)
- [PGQueuer Docs](https://janbjorge.github.io/pgqueuer/)
- [Architecture](https://janbjorge.github.io/pgqueuer/reference/architecture/)
- [Rate Limiting](https://janbjorge.github.io/pgqueuer/guides/rate-limiting/)
- [Completion Tracking](https://janbjorge.github.io/pgqueuer/guides/completion-tracking/)
