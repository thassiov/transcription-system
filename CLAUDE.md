# Echo - Transcription System

A self-hosted transcription system with speaker diarization using PGQueuer for job management.

## Quick Reference

| Component | Location | DNS | Purpose |
|-----------|----------|-----|---------|
| **Broker** | LXC on pve-personal | broker.echo.grid.local | API, web UI, job queue |
| **Worker** | gaming-pc (WSL) | worker.echo.grid.local | GPU transcription |
| **Client** | Any machine (Docker) | N/A | Batch processing |

## Documentation

All design documents are in `docs/`:

| Document | Purpose |
|----------|---------|
| `PROJECT-PLAN.md` | Master plan, architecture, phases |
| `entrypoints.md` | How files enter the system |
| `broker-api.md` | REST API specification |
| `worker-implementation.md` | Worker with PGQueuer |
| `progress-reporting.md` | Real-time progress via NOTIFY |
| `remote-client.md` | Docker client for local files |
| `schema.sql` | Database schema |

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              grid.local                                      │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────┐    │
│  │  Broker (broker.echo.grid.local)                                     │    │
│  │                                                                      │    │
│  │  REST API ──► File Processor ──► PGQueuer ──► PostgreSQL            │    │
│  │  Web UI                                                              │    │
│  │  Directory Watch                                                     │    │
│  │  Progress Listener (NOTIFY)                                          │    │
│  │                                                                      │    │
│  └──────────────────────────────────┬───────────────────────────────────┘    │
│                                     │                                        │
│                                     │ LISTEN/NOTIFY + HTTP                   │
│                                     ▼                                        │
│  ┌─────────────────────────────────────────────────────────────────────┐    │
│  │  Worker (gaming-pc)                                                  │    │
│  │                                                                      │    │
│  │  PGQueuer Worker ──► Download ──► Speaches ──► Upload Results       │    │
│  │  pg_notify() for progress                                           │    │
│  │                                                                      │    │
│  └─────────────────────────────────────────────────────────────────────┘    │
│                                                                              │
└──────────────────────────────────────────────────────────────────────────────┘
```

## Directory Structure

```
echo/
├── CLAUDE.md                    # This file
├── README.md                    # User setup instructions
│
├── broker/                      # Broker service (NEW - to be created)
│   ├── main.py
│   ├── routes/
│   ├── services/
│   └── Dockerfile
│
├── worker/                      # Worker service
│   ├── server.py               # Current Flask server (to be adapted)
│   ├── docker-compose.yml
│   └── Dockerfile
│
├── client/                      # Remote client (NEW - to be created)
│   ├── main.py
│   └── Dockerfile
│
├── docs/                        # Documentation
│   ├── PROJECT-PLAN.md
│   ├── entrypoints.md
│   ├── broker-api.md
│   └── ...
│
├── orchestrator/                # LEGACY - being replaced by broker
├── whisper-server/              # LEGACY - replaced by worker + speaches
└── shared/                      # LEGACY - replaced by PGQueuer
```

## Key Changes from v1

| v1 (Old) | v2 (New) |
|----------|----------|
| HTTP push (orchestrator → worker) | Pull model (worker pulls from queue) |
| SQLAlchemy + custom jobs | PGQueuer |
| Celery (optional) | PGQueuer only |
| In-memory fallback | PostgreSQL required |
| orchestrator name | broker name |
| Flask API on worker | PGQueuer entrypoint |

## Database

**Host:** postgres.grid.local  
**Database:** echo

Setup:
```bash
# Create database
psql -h postgres.grid.local -U postgres
CREATE DATABASE echo;
CREATE USER echo WITH PASSWORD '<password>';
GRANT ALL PRIVILEGES ON DATABASE echo TO echo;

# Install PGQueuer schema
pgq install --dsn postgresql://echo:pass@postgres.grid.local/echo

# Apply Echo schema
psql -h postgres.grid.local -U echo -d echo -f docs/schema.sql
```

## Running

### Broker (LXC)
```bash
cd broker
uvicorn main:app --host 0.0.0.0 --port 8080
```

### Worker (gaming-pc)
```bash
cd worker
docker compose up -d
pgq run worker.main:main --max-concurrent-tasks 1
```

### Remote Client (your laptop)
```bash
docker run -v ~/Desktop:/data -v ~/.local/share/echo:/registry \
  -e BROKER_URL=http://broker.echo.grid.local \
  echo-client --sync
```

## Notes for Claude Code

1. **Worker code exists and is robust** - Reuse transcription logic from `worker/server.py`
2. **Progress reporting works** - Just need to change callback to `pg_notify()`
3. **Broker is NEW** - Create from scratch using FastAPI
4. **Client is NEW** - Create from scratch
5. **Use PGQueuer** - Not Celery, not custom job queue
6. **DNS naming** - echo.grid.local, broker.echo.grid.local, worker.echo.grid.local
