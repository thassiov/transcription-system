# Meeting Transcription System

A self-hosted system for automatically transcribing meeting recordings with speaker diarization.

## Architecture (v2)

```
┌─────────────────────────────────────────────────────────────────┐
│                         PostgreSQL                               │
│                     (postgres.grid.local)                        │
│                                                                 │
│  jobs table = THE QUEUE (FOR UPDATE SKIP LOCKED)                │
│  workers, settings tables                                        │
└──────────────────────────────┬──────────────────────────────────┘
                               │
          ┌────────────────────┴────────────────────┐
          │                                         │
          ▼                                         ▼
┌─────────────────────────────────────┐   ┌─────────────────────────────────────┐
│ PROXMOX LXC (orchestrator)          │   │ GAMING PC (worker)                   │
│                                     │   │                                      │
│  • Watches directories              │   │  • WhisperX + small model            │
│  • Creates jobs in PostgreSQL       │   │  • Speaker diarization (pyannote)    │
│  • Sends files via HTTP (for now)   │   │  • REST API for transcription        │
│  • Web dashboard on port 8080       │   │  • Polls PostgreSQL for jobs (v2)    │
│  • Prometheus metrics               │   │  • Prometheus metrics                │
└─────────────────────────────────────┘   └─────────────────────────────────────┘
```

**v2 Features:**
- PostgreSQL-backed job queue (persists across restarts)
- Checksum-based deduplication (no re-processing duplicates)
- Structured JSON logging (Loki-compatible)
- Prometheus metrics for observability
- Model TTL keep-warm (faster consecutive jobs)
- Graceful fallback to in-memory tracking if DB unavailable

## Directory Structure

```
transcription-system/
├── CLAUDE.md                    # This file - instructions for Claude Code
├── README.md                    # User setup instructions
│
├── shared/                      # Shared database modules (v2)
│   ├── __init__.py              # Package exports
│   ├── db.py                    # PostgreSQL connection & session management
│   ├── models.py                # SQLAlchemy models (Job, Worker, Setting)
│   ├── jobs.py                  # Job queue operations (create, claim, complete)
│   ├── schema.sql               # Database schema (tables, views, indexes)
│   └── requirements.txt         # SQLAlchemy, psycopg2-binary
│
├── whisper-server/              # → Deploy on Windows Gaming PC
│   ├── server.py                # Flask API server (structured logging, metrics)
│   ├── transcribe.py            # WhisperX transcription (model TTL, OOM recovery)
│   ├── requirements.txt
│   ├── install.bat              # One-click Windows installer
│   ├── run.bat                  # Start server
│   └── install-service.bat      # Install as Windows service
│
├── orchestrator/                # → Deploy on Proxmox LXC
│   ├── watcher.py               # Main orchestrator loop
│   ├── jobs.py                  # JobManager (PostgreSQL with fallback)
│   ├── client.py                # HTTP client for whisper-server
│   ├── formatter.py             # JSON → SRT/VTT/TXT converters
│   ├── dashboard.py             # Web UI for monitoring
│   ├── config.yaml              # Configuration file
│   ├── requirements.txt
│   ├── install.sh               # Linux installer
│   └── transcription-orchestrator.service  # systemd unit
│
├── scripts/                     # Utility scripts
│   └── init-db.py               # Initialize PostgreSQL schema
│
└── docs/                        # Architecture documentation
    ├── architecture-v2-proposal.md
    ├── worker-architecture.md
    ├── orchestrator-architecture.md
    ├── logging-specification.md
    ├── observability.md
    └── testing-strategy.md
```

## Key Files to Modify

### To change transcription settings:
- `whisper-server/transcribe.py` - Model size, batch size, device settings
  ```python
  MODEL_SIZE = "small"  # Options: tiny, base, small, medium
  BATCH_SIZE = 8        # Reduce if OOM errors
  ```

### To change watch directories or output formats:
- `orchestrator/config.yaml` - All orchestrator settings
  ```yaml
  watch:
    directories:
      - "/mnt/copyparty/meetings"
  output:
    formats:
      - json
      - srt
      - txt
  ```

### To modify the dashboard UI:
- `orchestrator/dashboard.py` - Contains `DASHBOARD_HTML` with embedded CSS/JS

### To change output file formats:
- `orchestrator/formatter.py` - Functions: `to_json()`, `to_srt()`, `to_vtt()`, `to_txt()`, `to_markdown()`

## Common Modifications

### Add a new output format
1. Add format function in `formatter.py`:
   ```python
   def to_csv(result: dict) -> str:
       # Your implementation
   ```
2. Register in `format_functions` dict in `save_all_formats()`
3. Add to `config.yaml` under `output.formats`

### Change speaker label format
In `formatter.py`, modify `to_srt()` or `to_txt()`:
```python
# Current: [SPEAKER_01]
# Change to: Speaker 1:
text = f"Speaker {seg['speaker'].split('_')[1]}:"
```

### Add notifications (e.g., ntfy.sh)
In `watcher.py`, after successful processing:
```python
import requests
requests.post("https://ntfy.sh/your-topic", data=f"Transcribed: {file_path.name}")
```

### Process specific file types only
In `config.yaml`:
```yaml
watch:
  extensions:
    - ".mp4"
    - ".mkv"
    # Remove or add extensions
```

### Skip speaker diarization for faster processing
In `config.yaml`:
```yaml
transcription:
  diarize: false  # Disables speaker identification
```

## API Reference

### Whisper Server (port 9000)

**Health check:**
```
GET /health
→ {"status": "ok", "model": "small", "gpu": "GTX 1650", ...}
```

**Transcribe:**
```
POST /transcribe
Content-Type: multipart/form-data
- file: <audio/video file>
- diarize: true/false
- language: auto/en/pt/es/...

→ {
    "success": true,
    "duration": 3600.5,
    "language": "en",
    "speakers": ["SPEAKER_00", "SPEAKER_01"],
    "segments": [
      {"start": 0.0, "end": 4.5, "speaker": "SPEAKER_00", "text": "..."}
    ],
    "text": "Full transcript..."
  }
```

### Dashboard (port 8080)

**Web UI:** `GET /`
**JSON status:** `GET /api/status`

## Database Setup (v2)

The v2 architecture uses PostgreSQL for job persistence. Setup:

```bash
# 1. Create database and user
psql -U postgres
CREATE DATABASE transcription;
CREATE USER transcription WITH PASSWORD 'your-password';
GRANT ALL PRIVILEGES ON DATABASE transcription TO transcription;
\c transcription
GRANT ALL ON SCHEMA public TO transcription;

# 2. Initialize schema
cd transcription-system
export POSTGRES_HOST=postgres.grid.local
export POSTGRES_PASSWORD=your-password
python scripts/init-db.py

# Or set DATABASE_URL for full control:
export DATABASE_URL=postgresql://transcription:password@postgres.grid.local:5432/transcription
python scripts/init-db.py
```

**Fallback mode:** If database is unavailable, the orchestrator falls back to in-memory
job tracking (v1 behavior). Jobs won't persist across restarts in this mode.

## Running the System

### Mode 1: HTTP Dispatch (v1 compatible, default)

Orchestrator sends files directly to the worker via HTTP.

**Worker (Gaming PC):**
```powershell
cd whisper-server
python server.py  # Listens on port 9000
```

**Orchestrator:**
```bash
cd orchestrator
python watcher.py config.yaml  # Uses whisper_server.url from config
```

### Mode 2: Celery Dispatch (v2)

Jobs are queued in PostgreSQL, worker pulls from queue.

**Worker (Gaming PC):**
```powershell
cd whisper-server
# Set database URL
set DATABASE_URL=postgresql://transcription:password@postgres.grid.local:5432/transcription
# Run Celery worker
celery -A tasks worker --loglevel=info --concurrency=1
```

**Orchestrator:**
```bash
cd orchestrator
# Enable Celery in config.yaml: celery.enabled: true
python watcher.py config.yaml
```

**Optional - Celery Beat (for periodic tasks):**
```bash
celery -A tasks beat --loglevel=info
```

**Optional - Flower (monitoring UI):**
```bash
pip install flower
celery -A tasks flower --port=5555
# Access at http://localhost:5555
```

## Testing Locally

### Test whisper-server (on Windows):
```powershell
cd whisper-server
python -m venv venv
venv\Scripts\activate
pip install torch --index-url https://download.pytorch.org/whl/cu118
pip install whisperx flask flask-cors
python server.py
# Test: curl http://localhost:9000/health
```

### Test orchestrator (on Linux/WSL):
```bash
cd orchestrator
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
# Edit config.yaml with test paths
python watcher.py config.yaml
# Dashboard: http://localhost:8080
```

## Dependencies

### whisper-server (Windows)
- Python 3.11
- CUDA 11.8
- FFmpeg
- PyTorch with CUDA
- WhisperX
- Flask

### orchestrator (Linux)
- Python 3.9+
- requests
- pyyaml
- flask
- watchdog
- sqlalchemy (v2)
- psycopg2-binary (v2)
- celery (v2, optional)

### whisper-server (Windows) - v2 additions
- celery
- sqlalchemy
- psycopg2-binary

## Hardware Requirements

### Whisper Server (GPU)
- NVIDIA GPU with 4GB+ VRAM
- 16GB RAM recommended
- CUDA 11.8 compatible

### Orchestrator
- Minimal: 512MB RAM, 1 CPU
- Just watches files and makes HTTP requests

## Notes for Claude Code

1. **The user has a GTX 1650 with 4GB VRAM** - stick to `small` or `medium` models
2. **Gaming PC runs Windows** - batch files for setup
3. **Orchestrator runs on Proxmox LXC** - Debian/Ubuntu
4. **Files come from Copyparty** - a file sharing server
5. **~48 existing recordings** to process, plus ongoing new ones
6. **User wants speaker diarization** - "who is talking"
7. **Dashboard should be visual** - dark theme, auto-refresh

When making changes:
- Test Python syntax before saving
- Keep GPU memory usage in mind (4GB limit)
- The orchestrator and whisper-server communicate over HTTP on the LAN
- Config is in YAML format
- Dashboard is a single-file Flask app with embedded HTML/CSS/JS
