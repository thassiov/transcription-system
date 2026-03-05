# Progress Reporting

Real-time progress updates from worker to dashboard using PostgreSQL NOTIFY.

## Overview

```
┌─────────────────┐         ┌─────────────────┐         ┌─────────────────┐
│     Worker      │         │   PostgreSQL    │         │     Broker      │
│                 │         │                 │         │                 │
│  pg_notify()    │────────►│  NOTIFY         │────────►│  LISTEN         │
│                 │         │  job_progress   │         │                 │
└─────────────────┘         └─────────────────┘         └────────┬────────┘
                                                                 │
                                                                 │ SSE
                                                                 ▼
                                                        ┌─────────────────┐
                                                        │    Dashboard    │
                                                        │    (Browser)    │
                                                        └─────────────────┘
```

## Flow

1. **Worker** processes job and periodically sends progress via `NOTIFY`
2. **PostgreSQL** delivers message to all connections listening on that channel
3. **Broker** receives notification, stores in `job_progress` table, pushes to clients via SSE
4. **Dashboard** receives real-time updates without polling

---

## Database Schema

```sql
-- Progress tracking table (persistent storage)
CREATE TABLE job_progress (
    job_id UUID PRIMARY KEY,
    stage TEXT NOT NULL,
    percent INTEGER NOT NULL CHECK (percent >= 0 AND percent <= 100),
    message TEXT,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Index for cleanup queries
CREATE INDEX idx_job_progress_updated_at ON job_progress(updated_at);
```

**Stages:**

| Stage | Percent Range | Description |
|-------|---------------|-------------|
| `downloading` | 0-10 | Worker downloading source audio from broker |
| `transcribing` | 10-60 | Whisper processing audio |
| `diarizing` | 60-90 | Speaker identification |
| `uploading` | 90-99 | Uploading results to broker |
| `complete` | 100 | Job finished successfully |
| `failed` | 0 | Job failed |

---

## NOTIFY Payload

```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "stage": "transcribing",
  "percent": 45,
  "message": "Processing segment 45/100"
}
```

**Payload limit:** 8000 bytes (plenty for progress updates)

---

## Worker Implementation

```python
# worker/progress.py

import json
from typing import Optional
import asyncpg

class ProgressReporter:
    """Report job progress via PostgreSQL NOTIFY."""
    
    def __init__(self, conn: asyncpg.Connection, job_id: str):
        self.conn = conn
        self.job_id = job_id
    
    async def update(
        self,
        stage: str,
        percent: int,
        message: Optional[str] = None
    ) -> None:
        """
        Send progress update via NOTIFY.
        
        Args:
            stage: Current processing stage
            percent: Progress percentage (0-100)
            message: Optional human-readable message
        """
        payload = json.dumps({
            "job_id": self.job_id,
            "stage": stage,
            "percent": percent,
            "message": message,
        })
        
        # Send NOTIFY to channel
        await self.conn.execute(
            "SELECT pg_notify('job_progress', $1)",
            payload
        )
    
    async def downloading(self, percent: int = 5) -> None:
        await self.update("downloading", percent, "Downloading source audio")
    
    async def transcribing(self, percent: int, segment: int = None, total: int = None) -> None:
        msg = f"Transcribing segment {segment}/{total}" if segment else "Transcribing audio"
        await self.update("transcribing", percent, msg)
    
    async def diarizing(self, percent: int = 75) -> None:
        await self.update("diarizing", percent, "Identifying speakers")
    
    async def uploading(self, percent: int = 95) -> None:
        await self.update("uploading", percent, "Uploading results")
    
    async def complete(self) -> None:
        await self.update("complete", 100, "Processing complete")
    
    async def failed(self, error: str) -> None:
        await self.update("failed", 0, f"Failed: {error}")
```

### Usage in Transcription Entrypoint

```python
# worker/transcribe.py

@pgq.entrypoint("transcribe", serialized_dispatch=True, accepts_context=True)
async def transcribe(job: Job, ctx: Context) -> None:
    # Get database connection from PGQueuer's driver
    conn = ctx.driver.connection  # or however PGQueuer exposes it
    
    progress = ProgressReporter(conn, str(job.id))
    
    try:
        # Download
        await progress.downloading(5)
        audio_path = await broker.download_source(file_id)
        await progress.downloading(10)
        
        # Transcribe
        await progress.transcribing(15)
        result = await speaches.transcribe(audio_path)
        await progress.transcribing(55)
        
        # Diarize
        await progress.diarizing(60)
        result = await speaches.diarize(audio_path, result)
        await progress.diarizing(85)
        
        # Upload
        await progress.uploading(90)
        await broker.upload_result(file_id, result)
        await progress.uploading(99)
        
        await progress.complete()
        
    except Exception as e:
        await progress.failed(str(e))
        raise
```

---

## Broker Implementation

### NOTIFY Listener

```python
# broker/progress_listener.py

import json
import asyncio
from typing import Callable, Awaitable
import asyncpg

class ProgressListener:
    """Listen for job progress updates via PostgreSQL NOTIFY."""
    
    def __init__(self, database_url: str):
        self.database_url = database_url
        self.conn: asyncpg.Connection = None
        self.handlers: list[Callable[[dict], Awaitable[None]]] = []
    
    async def start(self) -> None:
        """Start listening for progress notifications."""
        self.conn = await asyncpg.connect(self.database_url)
        
        # Add listener for the channel
        await self.conn.add_listener('job_progress', self._on_notify)
    
    async def stop(self) -> None:
        """Stop listening and close connection."""
        if self.conn:
            await self.conn.remove_listener('job_progress', self._on_notify)
            await self.conn.close()
    
    def add_handler(self, handler: Callable[[dict], Awaitable[None]]) -> None:
        """Add a handler to be called on progress updates."""
        self.handlers.append(handler)
    
    def _on_notify(
        self,
        connection: asyncpg.Connection,
        pid: int,
        channel: str,
        payload: str
    ) -> None:
        """Handle incoming NOTIFY."""
        try:
            data = json.loads(payload)
            # Schedule handlers to run
            for handler in self.handlers:
                asyncio.create_task(handler(data))
        except json.JSONDecodeError:
            pass  # Ignore malformed payloads
```

### Store Progress in Database

```python
# broker/progress_store.py

import asyncpg

class ProgressStore:
    """Store progress updates in database."""
    
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
    
    async def update(self, data: dict) -> None:
        """Store progress update."""
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO job_progress (job_id, stage, percent, message, updated_at)
                VALUES ($1, $2, $3, $4, NOW())
                ON CONFLICT (job_id) DO UPDATE SET
                    stage = EXCLUDED.stage,
                    percent = EXCLUDED.percent,
                    message = EXCLUDED.message,
                    updated_at = NOW()
            """, 
                data["job_id"],
                data["stage"],
                data["percent"],
                data.get("message")
            )
    
    async def get(self, job_id: str) -> dict | None:
        """Get current progress for a job."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM job_progress WHERE job_id = $1",
                job_id
            )
            if row:
                return dict(row)
            return None
```

### SSE Endpoint for Dashboard

```python
# broker/routes.py

from fastapi import FastAPI
from sse_starlette.sse import EventSourceResponse
import asyncio
import json

app = FastAPI()

# Global set of SSE client queues
sse_clients: dict[str, list[asyncio.Queue]] = {}

async def broadcast_progress(data: dict) -> None:
    """Broadcast progress update to all SSE clients watching this job."""
    job_id = data["job_id"]
    if job_id in sse_clients:
        for queue in sse_clients[job_id]:
            await queue.put(data)

# Register this as a handler for the ProgressListener
progress_listener.add_handler(broadcast_progress)

@app.get("/jobs/{job_id}/progress/stream")
async def stream_progress(job_id: str):
    """SSE stream for real-time progress updates."""
    
    async def event_generator():
        queue = asyncio.Queue()
        
        # Register this client
        if job_id not in sse_clients:
            sse_clients[job_id] = []
        sse_clients[job_id].append(queue)
        
        try:
            # Send current progress immediately
            current = await progress_store.get(job_id)
            if current:
                yield {
                    "event": "progress",
                    "data": json.dumps(current)
                }
            
            # Stream updates as they arrive
            while True:
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=30)
                    yield {
                        "event": "progress",
                        "data": json.dumps(data)
                    }
                    
                    # Stop streaming when complete or failed
                    if data["stage"] in ("complete", "failed"):
                        break
                        
                except asyncio.TimeoutError:
                    # Send keepalive
                    yield {"event": "ping", "data": ""}
                    
        finally:
            # Unregister client
            sse_clients[job_id].remove(queue)
            if not sse_clients[job_id]:
                del sse_clients[job_id]
    
    return EventSourceResponse(event_generator())
```

---

## Dashboard Client

```javascript
// dashboard.js

function watchJobProgress(jobId) {
    const eventSource = new EventSource(`/jobs/${jobId}/progress/stream`);
    
    eventSource.addEventListener('progress', (event) => {
        const data = JSON.parse(event.data);
        updateProgressUI(data);
    });
    
    eventSource.addEventListener('ping', () => {
        // Keepalive, ignore
    });
    
    eventSource.onerror = () => {
        console.error('SSE connection lost');
        eventSource.close();
    };
    
    return eventSource;
}

function updateProgressUI(data) {
    const progressBar = document.getElementById(`progress-${data.job_id}`);
    const statusText = document.getElementById(`status-${data.job_id}`);
    
    progressBar.style.width = `${data.percent}%`;
    progressBar.setAttribute('aria-valuenow', data.percent);
    statusText.textContent = data.message || data.stage;
    
    if (data.stage === 'complete') {
        progressBar.classList.add('bg-success');
    } else if (data.stage === 'failed') {
        progressBar.classList.add('bg-danger');
    }
}
```

---

## Broker API Endpoint (Polling Fallback)

For clients that don't support SSE:

```python
@app.get("/jobs/{job_id}/progress")
async def get_progress(job_id: str):
    """Get current progress (polling fallback)."""
    progress = await progress_store.get(job_id)
    
    if not progress:
        # Job might be queued but not started
        return {
            "job_id": job_id,
            "stage": "queued",
            "percent": 0,
            "message": "Waiting in queue"
        }
    
    return progress
```

---

## Cleanup

Progress records should be cleaned up after job completion:

```python
# Run periodically (e.g., via PGQueuer schedule)
@pgq.schedule("cleanup_progress", "0 * * * *")  # Every hour
async def cleanup_old_progress(schedule):
    """Remove progress records older than 24 hours."""
    async with pool.acquire() as conn:
        await conn.execute("""
            DELETE FROM job_progress
            WHERE updated_at < NOW() - INTERVAL '24 hours'
        """)
```

---

## Summary

| Component | Responsibility |
|-----------|----------------|
| **Worker** | Sends `pg_notify('job_progress', payload)` during processing |
| **PostgreSQL** | Routes NOTIFY to all listeners |
| **Broker Listener** | Receives NOTIFY, stores in DB, broadcasts to SSE clients |
| **Broker SSE** | Pushes updates to dashboard in real-time |
| **Dashboard** | Displays progress bar, updates via SSE |

**Benefits:**
- Real-time updates (no polling)
- Worker doesn't need HTTP client for progress
- Progress survives broker restart (stored in DB)
- Multiple dashboards can watch same job
- Uses existing PostgreSQL connection
