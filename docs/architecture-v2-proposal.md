# Transcription System v2 - Architecture Proposal

## Current State vs Proposed

### Current Architecture (v1)

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│  Watch Dir  │────►│ Orchestrator│────►│   Worker    │
│  (NAS/local)│     │  (watcher)  │     │ (gaming-pc) │
└─────────────┘     └─────────────┘     └─────────────┘
                           │
                    In-memory state
                    File-based markers
```

**Problems:**
- State lost on restart (except marker files)
- No persistence for job history
- No real queue (just poll + process)
- No handling of worker/orchestrator disconnection
- Tightly coupled to file system layout

---

### Proposed Architecture (v2)

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              CLIENT MACHINES                                 │
│                                                                              │
│   ┌──────────────┐    ┌──────────────┐    ┌──────────────┐                  │
│   │   portus     │    │   pharos     │    │   zaga       │                  │
│   │  (desktop)   │    │  (server)    │    │  (work vm)   │                  │
│   │              │    │              │    │              │                  │
│   │  OBS →       │    │  dir watcher │    │  manual      │                  │
│   │  ~/Desktop/  │    │              │    │              │                  │
│   └──────┬───────┘    └──────┬───────┘    └──────┬───────┘                  │
│          │                   │                   │                          │
│          └───────────────────┼───────────────────┘                          │
│                              │                                               │
│                        Sync/Upload                                           │
│                      (rclone, rsync,                                         │
│                       or API upload)                                         │
│                              │                                               │
└──────────────────────────────┼──────────────────────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                              GRID.LOCAL INFRASTRUCTURE                        │
│                                                                               │
│   ┌─────────────────────────────────────────────────────────────────────┐    │
│   │                         STAGING STORAGE                              │    │
│   │                     (NAS: /storage/transcription/inbox)              │    │
│   │                                                                      │    │
│   │   TODO: New SSD for dedicated transcription storage                  │    │
│   │   For now: use existing NAS path or local temp                       │    │
│   │                                                                      │    │
│   └───────────────────────────────┬──────────────────────────────────────┘    │
│                                   │                                           │
│                                   ▼                                           │
│   ┌───────────────────────────────────────────────────────────────────────┐  │
│   │                          ORCHESTRATOR                                  │  │
│   │                                                                        │  │
│   │   ┌─────────────┐    ┌─────────────┐    ┌─────────────────────────┐   │  │
│   │   │   Watcher   │───►│ Job Creator │───►│      PostgreSQL         │   │  │
│   │   │ (inotify or │    │             │    │      10.0.0.100         │   │  │
│   │   │  polling)   │    └─────────────┘    │                         │   │  │
│   │   └─────────────┘                       │  ┌─────────────────┐    │   │  │
│   │                                         │  │   jobs table    │    │   │  │
│   │   ┌─────────────┐                       │  │   (THE QUEUE)   │    │   │  │
│   │   │  Dashboard  │◄──────────────────────┤  ├─────────────────┤    │   │  │
│   │   │   Web UI    │                       │  │   workers       │    │   │  │
│   │   │  Port 8080  │                       │  │   settings      │    │   │  │
│   │   │  (Flower?)  │                       │  │   history       │    │   │  │
│   │   └─────────────┘                       │  └─────────────────┘    │   │  │
│   │                                         │                         │   │  │
│   │                                         └────────────┬────────────┘   │  │
│   │                                                      │                │  │
│   └──────────────────────────────────────────────────────┼────────────────┘  │
│                                                          │                   │
│                                                          │ Celery polls      │
│                                                          │ PostgreSQL        │
│                                                          │ for pending jobs  │
│                                                          │                   │
│   ┌──────────────────────────────────────────────────────▼────────────────┐  │
│   │                            WORKER                                      │  │
│   │                         (gaming-pc)                                    │  │
│   │                                                                        │  │
│   │   ┌─────────────┐    ┌─────────────┐    ┌─────────────┐               │  │
│   │   │   Celery    │───►│  WhisperX   │───►│   Result    │               │  │
│   │   │   Worker    │    │  Pipeline   │    │   Store     │               │  │
│   │   │             │    │             │    │             │               │  │
│   │   │  Polls PG   │    │  GPU        │    │  Write to   │               │  │
│   │   │  for jobs   │    │  inference  │    │  PostgreSQL │               │  │
│   │   └─────────────┘    └─────────────┘    └──────┬──────┘               │  │
│   │                                                │                       │  │
│   │   On disconnect: store result locally,         │                       │  │
│   │   retry upload when connection restored        │                       │  │
│   │                                                │                       │  │
│   └────────────────────────────────────────────────┼───────────────────────┘  │
│                                                    │                          │
│                                                    │ Result + status          │
│                                                    ▼                          │
│   ┌────────────────────────────────────────────────────────────────────────┐ │
│   │                         OUTPUT ORGANIZATION                             │ │
│   │                                                                         │ │
│   │   /storage/transcription/                                               │ │
│   │   ├── inbox/              # Incoming files (watched)                    │ │
│   │   ├── processing/         # Currently being transcribed                 │ │
│   │   ├── completed/          # Organized output                            │ │
│   │   │   └── 2026-03-02/                                                   │ │
│   │   │       └── meeting-standup/                                          │ │
│   │   │           ├── meeting-standup.mp4       # Source file               │ │
│   │   │           ├── meeting-standup.json      # Full transcript           │ │
│   │   │           ├── meeting-standup.srt       # Subtitles                 │ │
│   │   │           ├── meeting-standup.txt       # Plain text                │ │
│   │   │           └── meeting-standup.md        # Markdown                  │ │
│   │   └── failed/             # Files that couldn't be processed            │ │
│   │                                                                         │ │
│   └─────────────────────────────────────────────────────────────────────────┘ │
│                                                                               │
└───────────────────────────────────────────────────────────────────────────────┘
```

---

## Why PostgreSQL-Only (No Valkey)

**The math:**
- Transcription jobs take 5-60+ minutes each
- Queue operations: maybe 1-10 per hour
- PostgreSQL can handle thousands of transactions per second

**Benefits of PostgreSQL-only:**
1. **One database** - Single source of truth, simpler ops
2. **ACID transactions** - Job state changes are atomic
3. **Rich queries** - History, stats, filtering all in SQL
4. **Built-in queue pattern** - `SELECT ... FOR UPDATE SKIP LOCKED`
5. **Future SQLite option** - Same patterns work for lightweight deployments

**What we lose:**
- Valkey's pub/sub (not needed - we poll)
- Sub-millisecond latency (not needed - jobs take minutes)

---

## PostgreSQL as Queue

The `jobs` table IS the queue. Workers claim jobs using row-level locking:

```sql
-- Worker claims next pending job
UPDATE jobs 
SET status = 'processing',
    worker_id = $1,
    started_at = NOW()
WHERE id = (
    SELECT id FROM jobs 
    WHERE status = 'pending'
    ORDER BY priority DESC, created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
RETURNING *;
```

`FOR UPDATE SKIP LOCKED` is the magic:
- Locks the row so other workers can't claim it
- `SKIP LOCKED` means if row is locked, try next one (no blocking)
- Works perfectly for job queues

---

## Components

### 1. PostgreSQL Schema

```sql
-- Database: transcription

-- Jobs table (this IS the queue)
CREATE TABLE jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    
    -- Source file
    source_path TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    source_size_bytes BIGINT,
    source_duration_seconds FLOAT,
    source_checksum TEXT,  -- SHA256 for deduplication
    
    -- Queue fields
    priority INTEGER DEFAULT 0,  -- Higher = more urgent
    status TEXT DEFAULT 'pending',  
    -- pending: waiting in queue
    -- processing: worker has claimed it
    -- completed: done successfully  
    -- failed: gave up after retries
    -- cancelled: user cancelled
    
    -- Processing state
    stage TEXT,  -- loading, transcribing, aligning, diarizing
    progress_percent INTEGER DEFAULT 0,
    worker_id TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    processing_time_seconds FLOAT,
    
    -- Transcription options
    options JSONB DEFAULT '{}',  -- {diarize: true, language: "auto", mode: "batch"}
    
    -- Result summary
    language TEXT,
    speakers TEXT[],
    segment_count INTEGER,
    word_count INTEGER,
    realtime_factor FLOAT,
    
    -- Output
    output_dir TEXT,
    output_formats TEXT[],  -- ['json', 'srt', 'vtt', 'txt']
    
    -- Errors & retries
    error_message TEXT,
    retry_count INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 5,
    last_error_at TIMESTAMPTZ,
    next_retry_at TIMESTAMPTZ  -- For exponential backoff
);

CREATE INDEX idx_jobs_queue ON jobs(status, priority DESC, created_at ASC) 
    WHERE status = 'pending';
CREATE INDEX idx_jobs_status ON jobs(status);
CREATE INDEX idx_jobs_worker ON jobs(worker_id) WHERE status = 'processing';
CREATE INDEX idx_jobs_checksum ON jobs(source_checksum);

-- Workers table
CREATE TABLE workers (
    id TEXT PRIMARY KEY,  -- Unique worker identifier
    hostname TEXT NOT NULL,
    registered_at TIMESTAMPTZ DEFAULT NOW(),
    last_heartbeat TIMESTAMPTZ DEFAULT NOW(),
    status TEXT DEFAULT 'idle',  -- idle, busy, offline
    current_job_id UUID REFERENCES jobs(id),
    
    -- Capabilities
    gpu_name TEXT,
    gpu_vram_bytes BIGINT,
    model_loaded TEXT,  -- Currently loaded whisper model
    
    -- Stats
    jobs_completed INTEGER DEFAULT 0,
    jobs_failed INTEGER DEFAULT 0,
    total_audio_seconds FLOAT DEFAULT 0
);

-- Settings table
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Insert default settings
INSERT INTO settings (key, value) VALUES
    ('transcription', '{"diarize": true, "language": "auto", "model": "small"}'),
    ('output', '{"formats": ["json", "srt", "txt"], "organize_by_date": true}'),
    ('processing', '{"max_retries": 5, "backoff_base_seconds": 60}'),
    ('watch_directories', '[]');

-- Function to update updated_at
CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER jobs_updated_at BEFORE UPDATE ON jobs
    FOR EACH ROW EXECUTE FUNCTION update_updated_at();
```

### 2. Celery Configuration

Celery with PostgreSQL as both broker AND result backend:

```python
# celery_app.py
from celery import Celery

app = Celery('transcription')

app.conf.update(
    # Use PostgreSQL for everything
    broker_url='sqla+postgresql://transcription:***@postgres.grid.local:5432/transcription',
    result_backend='db+postgresql://transcription:***@postgres.grid.local:5432/transcription',
    
    # Single worker, single job at a time (one GPU)
    worker_concurrency=1,
    worker_prefetch_multiplier=1,
    
    # Long-running job settings
    task_track_started=True,
    task_time_limit=7200,           # 2h hard limit
    task_soft_time_limit=3600,      # 1h soft limit
    
    # Reliability
    task_acks_late=True,            # ACK only after completion
    task_reject_on_worker_lost=True, # Requeue if worker dies
    
    # Events for monitoring
    worker_send_task_events=True,
    task_send_sent_event=True,
)
```

**Note:** Celery's SQLAlchemy broker is less efficient than Redis, but for our throughput (jobs/hour, not jobs/second), it's fine.

### 3. Worker with Local Fallback

```python
# worker/tasks.py
from pathlib import Path
import json

PENDING_RESULTS_DIR = Path("/data/pending_results")

@app.task(bind=True, max_retries=5)
def transcribe(self, job_id: str, file_path: str, options: dict):
    """Main transcription task."""
    try:
        # Update status to processing
        update_job_status(job_id, 'processing', worker_id=self.request.hostname)
        
        # Run transcription
        result = run_transcription(file_path, options)
        
        # Try to store result
        try:
            complete_job(job_id, result)
        except DatabaseConnectionError:
            # Can't reach PostgreSQL - store locally
            store_result_locally(job_id, result)
            raise  # Let Celery retry later
            
        return result
        
    except SoftTimeLimitExceeded:
        fail_job(job_id, "Soft time limit exceeded")
        raise
    except Exception as e:
        # Exponential backoff retry
        fail_job(job_id, str(e), increment_retry=True)
        raise self.retry(exc=e, countdown=60 * (2 ** self.request.retries))


def store_result_locally(job_id: str, result: dict):
    """Store result locally when DB unreachable."""
    PENDING_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = PENDING_RESULTS_DIR / f"{job_id}.json"
    path.write_text(json.dumps({
        "job_id": job_id,
        "result": result,
        "stored_at": datetime.now().isoformat(),
    }))
    logger.warning(f"Stored result locally: {path}")


@app.task
def sync_pending_results():
    """Periodic task to sync locally stored results."""
    synced = 0
    for path in PENDING_RESULTS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text())
            complete_job(data["job_id"], data["result"])
            path.unlink()
            synced += 1
            logger.info(f"Synced pending result: {data['job_id']}")
        except Exception as e:
            logger.error(f"Failed to sync {path}: {e}")
    return synced


# Run sync every 5 minutes
app.conf.beat_schedule = {
    'sync-pending-results': {
        'task': 'worker.tasks.sync_pending_results',
        'schedule': 300.0,
    },
}
```

### 4. Dashboard

**Option A: Use Flower + Extend**

Flower provides:
- Real-time task monitoring
- Worker status
- Task history
- Basic controls (revoke, terminate)

We'd extend with:
- Custom pages for job management
- File upload
- Output browsing

**Option B: Build on Existing Dashboard**

Keep our Flask dashboard, add:
- PostgreSQL queries instead of in-memory state
- Job submission forms
- Integration with Celery events

**Recommendation:** Start with Flower for monitoring, extend our dashboard for job management UI. They can coexist on different ports.

---

## Watch Directories

### Current (for immediate use)

```yaml
# config.yaml
watch:
  directories:
    # OBS recordings on portus (synced or mounted)
    - path: "/storage/obs-recordings"  # Synced from ~/Desktop on portus
      source: "portus-obs"
    
    # Manual uploads
    - path: "/storage/transcription/inbox"
      source: "manual"
```

### OBS on Portus

OBS saves to `~/Desktop/` by default. Options:

1. **Sync periodically** (simplest for now):
   ```bash
   # Cron on portus, every 5 min
   rsync -avz ~/Desktop/*.mkv nas:/storage/obs-recordings/
   ```

2. **Mount NAS directory** (when SSD ready):
   ```bash
   # OBS saves directly to NAS
   # Configure OBS output to /mnt/nas/transcription/inbox/
   ```

3. **Inotify + immediate sync** (more complex):
   ```bash
   # Watch and sync immediately on file close
   inotifywait -m ~/Desktop -e close_write | while read dir action file; do
       rsync "$dir/$file" nas:/storage/obs-recordings/
   done
   ```

---

## Data Flow: Happy Path

```
1. OBS finishes recording → ~/Desktop/recording.mkv (portus)
         │
         │ rsync (periodic or immediate)
         ▼
2. File arrives in /storage/obs-recordings/ (NAS)
         │
         │ Orchestrator watcher detects
         ▼
3. Orchestrator checks:
   - File stable? (not being written)
   - Already processed? (checksum in DB)
   - Valid format?
         │
         ▼
4. Creates job in PostgreSQL
   - status: 'pending'
   - source_path, checksum, duration
   - Moves file to /storage/transcription/processing/
         │
         │ Celery picks up (or direct DB poll)
         ▼
5. Worker claims job
   - UPDATE ... FOR UPDATE SKIP LOCKED
   - status: 'processing'
   - Downloads file (or accesses via NAS mount)
         │
         ▼
6. Transcription runs
   - stage: loading → transcribing → aligning → diarizing
   - Progress updates to PostgreSQL
         │
         ▼
7. Transcription completes
   - Result written to PostgreSQL
   - status: 'completed'
         │
         │ Orchestrator (or worker) organizes
         ▼
8. Output organization
   - Creates /storage/transcription/completed/2026-03-02/recording/
   - Moves source + outputs there
   - Updates job.output_dir
         │
         ▼
9. Done
   - Job visible in dashboard
   - Files organized in completed/
```

---

## Migration Plan

### Phase 1: PostgreSQL Integration (Current Sprint)

1. Create database schema
2. Modify orchestrator to write jobs to PostgreSQL
3. Modify worker to poll PostgreSQL (can keep HTTP API temporarily)
4. Dashboard reads from PostgreSQL
5. Test with manual file drops

### Phase 2: Celery Integration

1. Add Celery with PostgreSQL broker
2. Worker becomes Celery worker
3. Remove HTTP API from worker (Celery handles dispatch)
4. Add Flower for monitoring

### Phase 3: Resilience

1. Local result store on worker
2. Periodic sync task
3. Health monitoring
4. Stale job detection

### Phase 4: Multi-Source (After SSD)

1. OBS direct-to-NAS mount
2. API upload endpoint
3. CLI tool
4. Web upload form

---

## File Structure (Proposed)

```
transcription-system/
├── docs/
│   ├── worker-architecture.md
│   ├── orchestrator-architecture.md
│   ├── testing-strategy.md
│   └── architecture-v2-proposal.md  # This file
├── orchestrator/
│   ├── watcher.py          # Directory watcher
│   ├── jobs.py             # Job management (PostgreSQL)
│   ├── dashboard.py        # Web UI
│   ├── client.py           # Worker communication (deprecated in v2)
│   ├── formatter.py        # Output formatters
│   └── config.yaml
├── worker/
│   ├── celery_app.py       # Celery configuration
│   ├── tasks.py            # Celery tasks
│   ├── transcribe.py       # WhisperX pipeline
│   ├── server.py           # HTTP API (deprecated in v2)
│   └── result_store.py     # Local fallback storage
├── shared/
│   ├── db.py               # PostgreSQL connection
│   ├── models.py           # SQLAlchemy models
│   └── schema.sql          # Database schema
└── tests/
    ├── test_jobs.py
    ├── test_worker.py
    └── integration/
```

---

## Summary

| Aspect | Decision |
|--------|----------|
| **Queue** | PostgreSQL `jobs` table with `FOR UPDATE SKIP LOCKED` |
| **Database** | PostgreSQL at `10.0.0.100:5432` |
| **Task Framework** | Celery with SQLAlchemy broker |
| **Dashboard** | Flower + custom Flask UI |
| **OBS Integration** | rsync from `~/Desktop` to NAS (for now) |
| **Disconnection** | Local result store + periodic sync |

---

## TODOs

- [ ] Create PostgreSQL database and schema
- [ ] Refactor orchestrator to use PostgreSQL
- [ ] Refactor worker to use Celery
- [ ] Set up rsync from portus for OBS recordings
- [ ] Test full pipeline
- [ ] Add Flower monitoring
- [ ] New SSD for dedicated storage (future)
- [ ] Direct OBS-to-NAS mount (future)
