# Local Test Setup

> Naming note (2026-12-18): the machine called `gaming-pc` in this document is now `windows-pc` (10.0.0.50). Echo is deployed by CI; see [deployment.md](deployment.md). The production stack no longer runs from a hand-copied compose file; this document is for development from portus.

This document describes the local development/testing configuration where components run on different machines.

## Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                    portus (10.0.0.220)                          │
│                    Linux development machine                     │
│                                                                 │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐             │
│  │   Broker    │  │  PostgreSQL │  │   Worker    │             │
│  │  (Docker)   │  │  (Docker)   │  │  (local)    │             │
│  │  :8080      │  │  :5433      │  │  :9090      │             │
│  └─────────────┘  └─────────────┘  └─────────────┘             │
│         │                │                │                     │
└─────────┼────────────────┼────────────────┼─────────────────────┘
          │                │                │
          │                │                │ HTTP :8000
          │                │                ▼
┌─────────┼────────────────┼─────────────────────────────────────┐
│         │                │       gaming-pc (10.0.0.158)        │
│         │                │       Windows + WSL2                │
│         │                │                                      │
│         │                │       ┌─────────────┐               │
│         │                │       │  Speaches   │               │
│         │                │       │  (Docker)   │               │
│         │                │       │  GPU: RTX   │               │
│         │                │       │  :8000      │               │
│         │                │       └─────────────┘               │
│         │                │                                      │
└─────────────────────────────────────────────────────────────────┘
```

## Why This Setup?

| Component | Location | Reason |
|-----------|----------|--------|
| Broker | portus (Docker) | Fast iteration, close to code |
| PostgreSQL | portus (Docker) | Fast iteration, easy access |
| Worker | portus (local Python) | **No Docker rebuild** for code changes |
| Speaches | gaming-pc (Docker) | **GPU required** for ML inference |

Running the worker locally (not in Docker) is key for fast development - you can edit code and restart immediately without rebuilding/pushing/pulling images.

---

## Machine Details

### portus (10.0.0.220)

Development Linux machine.

**Specs:**
- OS: Linux
- Network: 10.0.0.220 (grid.local)
- Storage: `/storage/dev/personal/echo` (project root)

**Running:**
- Docker containers: `echo-local-broker`, `echo-local-postgres`
- Local process: `python -m worker.main`

### gaming-pc (10.0.0.158)

Windows machine with NVIDIA GPU.

**Specs:**
- OS: Windows 11 + WSL2 (Ubuntu)
- GPU: NVIDIA RTX (CUDA capable)
- Network: 10.0.0.158 (DHCP - may change!)

**Running:**
- Docker in WSL2: `speaches` container

**Important:** gaming-pc gets its IP via DHCP. The current IP is 10.0.0.158 but this may change after reboot. Check with:
```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@gaming-pc.grid.local 'ipconfig | findstr IPv4'
```

---

## Starting the Environment

### 1. Start Local Stack on portus

```bash
cd /storage/dev/personal/echo
docker compose -f deploy/docker/dev/docker-compose.local.yml up -d --build
```

This starts:
- `echo-dev-postgres` on port 5433
- `echo-dev-broker` on port 8080
- `echo-dev-worker` on port 9090 (connects to speaches on gaming-pc)

Verify:
```bash
docker compose -f deploy/docker/dev/docker-compose.local.yml ps
curl http://localhost:8080/health
```

**Note:** Worker will fail health checks until Speaches is running on gaming-pc.

### 2. Start Speaches on gaming-pc

First, sync the dev compose and patches to gaming-pc:

```bash
cd /storage/dev/personal/echo

# Sync compose file and patches to Windows
scp deploy/docker/dev/docker-compose.speaches.yml 'thassio victor'@10.0.0.158:/tmp/
scp worker/patches/*.sh 'thassio victor'@10.0.0.158:/tmp/

# Copy from Windows to WSL
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "
  mkdir -p ~/echo/patches &&
  cp /mnt/c/tmp/docker-compose.speaches.yml ~/echo/ &&
  cp /mnt/c/tmp/*.sh ~/echo/patches/"'
```

Start Speaches:

```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 \
  'wsl -d Ubuntu -e bash -lc "cd ~/echo && docker compose -f docker-compose.speaches.yml up -d"'
```

The startup script will automatically:
1. Download required models (whisper, wespeaker, segmentation) if not already cached
2. Apply streaming patches (SegmentEvent/DoneEvent)
3. Start the Speaches server

First startup takes longer due to model downloads (~2-3 minutes). Subsequent starts are fast since models are cached in the Docker volume.

Verify Speaches is running:
```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "docker ps --filter name=speaches"'
```

### 3. Verify Speaches is Reachable

From portus:
```bash
curl http://10.0.0.158:8000/health
# Should return: {"message":"OK"}
```

If this times out, check:
1. Port forwarding is configured
2. Windows firewall allows port 8000
3. Speaches container is healthy

### 5. Start Worker on portus (Local Python)

```bash
cd /storage/dev/personal/echo
source .venv/bin/activate

ECHO_WORKER_DATABASE_URL="postgresql://echo:echo@localhost:5433/echo" \
ECHO_WORKER_BROKER_URL="http://localhost:8080" \
ECHO_WORKER_SPEACHES_URL="http://10.0.0.158:8000" \
ECHO_WORKER_LOG_LEVEL="INFO" \
python -m worker.main
```

Or to run in background with logs:
```bash
ECHO_WORKER_DATABASE_URL="postgresql://echo:echo@localhost:5433/echo" \
ECHO_WORKER_BROKER_URL="http://localhost:8080" \
ECHO_WORKER_SPEACHES_URL="http://10.0.0.158:8000" \
ECHO_WORKER_LOG_LEVEL="INFO" \
python -m worker.main > /tmp/worker.log 2>&1 &

tail -f /tmp/worker.log
```

---

## Docker Compose Files

### File Organization

```
deploy/docker/
├── docker-compose.worker.yml      # Production: worker + speaches (gaming-pc)
└── dev/
    ├── docker-compose.local.yml    # Dev: worker + broker + postgres (portus)
    └── docker-compose.speaches.yml # Dev: speaches only (gaming-pc)

tests/e2e/
└── docker-compose.e2e.yml         # E2E tests: all mocked, self-contained
```

| Compose | Deploy To | Services | Purpose |
|---------|-----------|----------|---------|
| `docker-compose.worker.yml` | gaming-pc | worker, speaches | Production, speaches internal |
| `dev/docker-compose.local.yml` | portus | worker, broker, postgres | Dev local stack |
| `dev/docker-compose.speaches.yml` | gaming-pc | speaches | Dev, port 8000 exposed |
| `docker-compose.e2e.yml` | portus | all + mocks | E2E tests, self-contained |

---

## Testing

### Run E2E Tests (Mocked, No GPU)

```bash
cd /storage/dev/personal/echo
docker compose -f tests/e2e/docker-compose.e2e.yml up -d --build
pytest tests/e2e/test_echo_e2e.py -v
docker compose -f tests/e2e/docker-compose.e2e.yml down -v
```

### Run Integration Tests (Real Speaches)

With the dev setup running (broker on portus, speaches on gaming-pc):

```bash
cd /storage/dev/personal/echo
source .venv/bin/activate

ECHO_BROKER_URL="http://localhost:8080" \
ECHO_SPEACHES_URL="http://10.0.0.158:8000" \
ECHO_POSTGRES_DSN="postgresql://echo:echo@localhost:5433/echo" \
pytest tests/e2e/test_echo_e2e.py -v
```

### Manual Test

Upload a file:
```bash
curl -X POST http://localhost:8080/upload \
  -F "file=@/path/to/audio.mp3" | jq .
```

Check job status:
```bash
curl http://localhost:8080/jobs/<job_id> | jq .
```

Watch progress:
```bash
watch -n1 'psql "postgresql://echo:echo@localhost:5433/echo" -c "SELECT job_id, stage, percent FROM job_progress ORDER BY job_id DESC LIMIT 5"'
```

Get transcription:
```bash
curl "http://localhost:8080/files/<file_id>/result?format=txt"
```

---

## Logs

### Broker Logs

```bash
docker logs -f echo-local-broker
```

### Worker Logs

```bash
tail -f /tmp/worker.log
```

### Speaches Logs

```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "docker logs -f speaches"'
```

### PostgreSQL

```bash
psql "postgresql://echo:echo@localhost:5433/echo"

# Useful queries:
SELECT * FROM job_progress ORDER BY job_id DESC LIMIT 10;
SELECT job_id, status, created FROM pgqueuer ORDER BY id DESC LIMIT 10;
SELECT job_id, status, created FROM pgqueuer_log ORDER BY job_id DESC LIMIT 10;
```

---

## Troubleshooting

### Speaches not reachable from portus

1. **Check Speaches is running:**
   ```bash
   ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "docker ps"'
   ```

2. **Check port forwarding:**
   ```bash
   ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'netsh interface portproxy show all'
   ```
   Should show `0.0.0.0:8000 -> 172.x.x.x:8000`

3. **Check firewall:**
   ```bash
   ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'powershell -Command "Get-NetFirewallRule -DisplayName *Speaches*"'
   ```

4. **Test from Windows host:**
   ```bash
   ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'curl http://localhost:8000/health'
   ```

5. **Check WSL IP hasn't changed:**
   ```bash
   ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e hostname -I'
   ```
   If changed, update port forwarding rules.

### Worker can't connect to broker

```bash
curl http://localhost:8080/health
```

If broker is down:
```bash
cd /storage/dev/personal/echo/tests/e2e
docker compose -f docker-compose.local-broker.yml up -d
```

### Jobs stuck in "queued"

Worker isn't running or can't connect to PostgreSQL.

```bash
# Check worker is running
ps aux | grep worker.main

# Check worker can reach postgres
psql "postgresql://echo:echo@localhost:5433/echo" -c "SELECT 1"
```

### Transcription fails with VAD error

```
RuntimeError: No clip timestamps found
```

The audio file doesn't have detectable speech. Try a different file with clear speech.

---

## Cleanup

### Stop everything on portus

```bash
cd /storage/dev/personal/echo
docker compose -f deploy/docker/dev/docker-compose.local.yml down
```

### Stop Speaches on gaming-pc

```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 \
  'wsl -d Ubuntu -e bash -lc "cd ~/echo && docker compose -f docker-compose.speaches.yml down"'
```

### Clean database (keep containers)

```bash
psql "postgresql://echo:echo@localhost:5433/echo" << EOF
DELETE FROM job_results;
DELETE FROM job_progress;
DELETE FROM job_metadata;
DELETE FROM files;
DELETE FROM pgqueuer_log;
DELETE FROM pgqueuer;
EOF
```

### Full reset (destroy volumes)

```bash
cd /storage/dev/personal/echo
docker compose -f deploy/docker/dev/docker-compose.local.yml down -v
```
