# Echo - Transcription System

Distributed audio/video transcription with speaker diarization.

## Architecture

```
┌─────────────┐     ┌─────────────┐     ┌────────────┐     ┌─────────────┐
│   Client    │────▶│   Broker    │────▶│ PostgreSQL │────▶│   Worker    │
│  (CLI/API)  │     │  (FastAPI)  │     │ (pgqueuer) │     │  (Python)   │
└─────────────┘     └─────────────┘     └────────────┘     └─────────────┘
                                                                  │
                                                                  ▼
                                                           ┌─────────────┐
                                                           │  Speaches   │
                                                           │ (GPU/Whisper)│
                                                           └─────────────┘
```

| Component | Purpose | Technology |
|-----------|---------|------------|
| **Client** | CLI for batch uploads, file watching | Python, httpx |
| **Broker** | REST API, file storage, job queue | FastAPI, asyncpg |
| **PostgreSQL** | Job queue, metadata, progress | PostgreSQL + pgqueuer |
| **Worker** | Job processing, transcription | Python, pgqueuer |
| **Speaches** | Speech-to-text, diarization | faster-whisper, pyannote |

## Quick Start

### Prerequisites

- Docker & Docker Compose
- PostgreSQL (or use docker-compose)
- GPU with CUDA (for Speaches)

### 1. Start the Stack

```bash
# Clone and start
git clone https://github.com/thassiov/echo.git
cd echo

# Start all services
docker compose up -d

# Check health
curl http://localhost:8080/health
```

### 2. Upload a File

```bash
# Upload via API
curl -X POST http://localhost:8080/upload \
  -F "file=@meeting.mp4" \
  -F 'options={"language":"auto","diarize":true}'

# Response: {"job_id": 123, "file_id": "uuid-here", "status": "queued"}
```

### 3. Check Status

```bash
# Get job status
curl http://localhost:8080/jobs/123

# Stream progress (SSE)
curl http://localhost:8080/jobs/123/progress/stream
```

### 4. Download Results

```bash
# Get transcription (JSON, SRT, TXT, VTT)
curl http://localhost:8080/files/{file_id}/result?format=json
curl http://localhost:8080/files/{file_id}/result?format=srt
```

## Components

### Broker

The API gateway and file storage layer.

```bash
cd broker
pip install -e .
python -m broker.main
```

**Environment:**
```bash
ECHO_DATABASE_URL=postgresql://echo:echo@localhost:5432/echo
ECHO_STORAGE_DIR=/storage/files
ECHO_HOST=0.0.0.0
ECHO_PORT=8080
```

### Worker

Processes jobs from the queue using Speaches.

```bash
cd worker
pip install -e .
python -m worker.main
```

**Environment:**
```bash
ECHO_DATABASE_URL=postgresql://echo:echo@localhost:5432/echo
ECHO_BROKER_URL=http://localhost:8080
ECHO_SPEACHES_URL=http://localhost:8000
```

### Client

CLI for batch processing local files.

```bash
cd client
pip install -e .

# Submit files and wait for results (default)
echo-client --data-dir ~/meetings --sync

# Submit files and exit immediately
echo-client --data-dir ~/meetings --submit-only

# Watch directory for new files continuously
echo-client --data-dir ~/meetings --watch
```

### Speaches

GPU-accelerated transcription service (external).

```bash
docker run -d --gpus all \
  -p 8000:8000 \
  ghcr.io/speaches-ai/speaches:latest
```

## API Reference

### Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/upload` | POST | Upload file for transcription |
| `/jobs` | GET | List all jobs |
| `/jobs/{id}` | GET | Get job details |
| `/jobs/{id}` | DELETE | Cancel job |
| `/jobs/{id}/progress` | GET | Get current progress |
| `/jobs/{id}/progress/stream` | GET | SSE progress stream |
| `/files/{id}/source` | GET | Download source audio |
| `/files/{id}/result` | GET | Download transcription |
| `/health` | GET | Health check |
| `/metrics` | GET | Prometheus metrics |

### Upload Options

```json
{
  "language": "auto",      // auto, en, pt, es, etc.
  "diarize": true,         // Enable speaker diarization
  "output_formats": ["json", "srt", "txt", "vtt"],
  "priority": 0            // Higher = processed first
}
```

### Output Formats

**JSON** - Full transcription with metadata:
```json
{
  "duration": 3600.5,
  "language": "en",
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [
    {
      "start": 0.0,
      "end": 4.5,
      "speaker": "SPEAKER_00",
      "text": "Hello everyone."
    }
  ]
}
```

**SRT** - Subtitles with speaker labels:
```
1
00:00:00,000 --> 00:00:04,500
[SPEAKER_00] Hello everyone.
```

**TXT** - Plain text transcript:
```
[00:00:00] SPEAKER_00: Hello everyone.
[00:00:05] SPEAKER_01: Thanks for joining.
```

## Development

### Setup

```bash
# Create virtualenv
python -m venv .venv
source .venv/bin/activate

# Install all components in dev mode
pip install -e broker/
pip install -e worker/
pip install -e client/

# Install dev dependencies
pip install -e ".[dev]"
```

### Quality Checks

```bash
# Linting
ruff check broker/ worker/ client/

# Type checking
mypy broker/ worker/

# Tests
pytest

# Coverage
pytest --cov=broker --cov=worker --cov=client
```

### Database

```bash
# Apply schema
psql -h localhost -U echo -d echo -f docs/schema.sql

# Or use migrations
alembic upgrade head
```

## Deployment

### Docker Compose (Recommended)

```yaml
# docker-compose.yml
services:
  broker:
    build: ./broker
    ports:
      - "8080:8080"
    environment:
      ECHO_DATABASE_URL: postgresql://echo:echo@postgres:5432/echo
    volumes:
      - ./storage:/storage

  worker:
    build: ./worker
    environment:
      ECHO_DATABASE_URL: postgresql://echo:echo@postgres:5432/echo
      ECHO_BROKER_URL: http://broker:8080
      ECHO_SPEACHES_URL: http://speaches:8000

  postgres:
    image: postgres:16
    environment:
      POSTGRES_USER: echo
      POSTGRES_PASSWORD: echo
      POSTGRES_DB: echo
    volumes:
      - postgres_data:/var/lib/postgresql/data

  speaches:
    image: ghcr.io/speaches-ai/speaches:latest
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]

volumes:
  postgres_data:
```

### Grid.local Setup

For the grid.local home lab:

| Service | Host | Port |
|---------|------|------|
| Broker | echo.grid.local | 8080 |
| Worker | windows-pc (Docker in WSL, GPU) | - (metrics 9091) |
| PostgreSQL | postgres.grid.local | 5432 |
| Speaches | windows-pc, Docker network only | 8000 (not published) |

Deployment is automatic: a push to `main` builds and deploys what changed. See [docs/deployment.md](docs/deployment.md) for how it works and how to operate it.

## Monitoring

### Prometheus Metrics

Both broker and worker expose `/metrics`:

```
# Broker
echo_jobs_total{status="completed"}
echo_upload_duration_seconds
echo_active_jobs

# Worker
echo_transcription_duration_seconds
echo_jobs_processed_total{status="success"}
```

### Health Checks

```bash
# Broker health
curl http://localhost:8080/health

# Worker health (checks Speaches connectivity)
curl http://localhost:9001/health
```

## Documentation

| Document | Purpose |
|----------|---------|
| [Architecture](docs/architecture.md) | System design and data flow |
| [Broker API](docs/broker-api.md) | Full API reference |
| [Worker](docs/worker-architecture.md) | Worker implementation details |
| [Testing](docs/TEST_PLAN.md) | Test strategy and coverage |
| [Observability](docs/observability.md) | Metrics and monitoring |
| [Deployment](docs/deployment.md) | How Echo is deployed by CI, operated, rolled back and rebuilt |
| [GPU watch](docs/gpu-watch.md) | The GPU watcher and how to read its log |
| [Client install](docs/client-install.md) | Installing the client on a workstation, using it, and the first real run |

## License

MIT
