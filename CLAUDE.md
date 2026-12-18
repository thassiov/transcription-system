# Echo - Transcription System

A self-hosted transcription system with speaker diarization using PGQueuer for job management.

## Quick Reference

| Component | Location | DNS | Purpose |
|-----------|----------|-----|---------|
| **Broker** | LXC 119 on pve-personal | echo.grid.local | FastAPI + PGQueuer job queue |
| **Worker** | windows-pc (Docker in WSL, GPU) | - | GPU transcription via Speaches, plus the GPU watch |
| **Client** | Any machine | N/A | Batch processing CLI |

## Documentation

All design documents are in `docs/`:

| Document | Purpose |
|----------|---------|
| `architecture.md` | System architecture diagram |
| `PROJECT-PLAN.md` | Master plan, phases |
| `broker-api.md` | REST API specification |
| `worker-implementation.md` | Worker with PGQueuer |
| `progress-reporting.md` | Real-time progress via NOTIFY |
| `remote-client.md` | Docker client for local files |
| `deployment.md` | How Echo is deployed by CI, operated, rolled back and rebuilt |
| `gpu-watch.md` | The GPU watcher: why, what it does, how to read its log |
| `client-install.md` | Installing the client (`deploy/client/install.sh`), using it, troubleshooting |

## Architecture

```
                    +------------------+
                    |   PostgreSQL     |
                    | postgres.grid.local |
                    |   (10.0.0.100)   |
                    +--------+---------+
                             |
              +--------------+--------------+
              |                             |
    +---------v---------+         +---------v---------+
    |   Echo Broker     |         |   Echo Worker     |
    | echo.grid.local   |         |   gaming-pc       |
    |   (10.0.0.66)     |         |   (10.0.0.158)    |
    |   LXC 119         |         |   Docker/WSL      |
    +-------------------+         +---------+---------+
                                            |
                                  +---------v---------+
                                  |    Speaches       |
                                  |  (Whisper Server) |
                                  |   localhost:8000  |
                                  +-------------------+
```

## Directory Structure

```
echo/
├── CLAUDE.md                    # This file
├── README.md                    # User setup instructions (needs update)
│
├── broker/                      # Broker service (FastAPI)
│   ├── main.py                 # Entry point
│   ├── routes/                 # API endpoints
│   ├── services/               # Business logic
│   └── tests/                  # Unit tests
│
├── worker/                      # Worker service (PGQueuer consumer)
│   ├── main.py                 # Entry point
│   ├── transcribe.py           # Transcription pipeline
│   └── tests/                  # Unit tests
│
├── client/                      # Remote CLI client
│   ├── main.py                 # Entry point
│   └── tests/                  # Unit tests
│
├── shared/                      # Shared code (models, utilities)
│
├── deploy/                      # Deployment docs and configs
│
├── docs/                        # Documentation
│   ├── architecture.md         # Current architecture
│   └── legacy/                 # Old v1 docs (reference only)
│
├── tests/                       # Additional tests
│   ├── e2e/                    # E2E test infrastructure
│   └── test_worker.py          # Worker merge algorithm tests
│
└── grafana/                     # Dashboards
    └── echo-dashboard.json
```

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
psql -h postgres.grid.local -U echo -d echo -f shared/schema.sql
```

## Running

### Broker (LXC 119)
```bash
# Via systemd (production)
sudo systemctl status echo-broker

# Manual
cd /opt/echo && source venv/bin/activate
echo-broker
```

### Worker (gaming-pc Docker)
```bash
# Check status
docker ps | grep echo

# Logs
docker logs -f echo-worker
```

### Remote Client
```bash
docker run -v ~/Desktop:/data -v ~/.local/share/echo:/registry \
  -e BROKER_URL=http://echo.grid.local:8080 \
  echo-client --sync
```

## Testing

```bash
# Unit tests
make test

# E2E tests (requires docker compose)
make test-e2e
```

## Deployment

Deployed by Forgejo Actions, not by hand. A push to `main` runs `.forgejo/workflows/deploy.yml`: it tests, builds the images that changed, and deploys them
(broker: Terraform and Ansible to container 119; worker stack: Docker Compose on windows-pc, through the runner labelled `windows-gpu`). Forgejo
(`git.grid.local:3000/thassiov/echo`) is the main remote and mirrors every push to GitHub.

- Redeploy or roll back: run the workflow by hand with no inputs, or with `version=<tag>` (broker) or `worker_version=<tag>` (worker). Tags are 8-character commit hashes.
- Full description, secrets, operating notes and how to rebuild: `docs/deployment.md`. The GPU watcher: `docs/gpu-watch.md`. The folder map: `deploy/README.md`.
- The Ansible playbooks in the grid.local repository that older notes mention are not used for Echo any more.
