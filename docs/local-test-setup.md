# Local Test Setup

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

### 1. Start Broker + PostgreSQL on portus

```bash
cd /storage/dev/personal/echo/tests/e2e
docker compose -f docker-compose.local-broker.yml up -d
```

This starts:
- `echo-local-postgres` on port 5433
- `echo-local-broker` on port 8080

Verify:
```bash
docker ps
curl http://localhost:8080/health
```

### 2. Start Speaches on gaming-pc

SSH to gaming-pc and start Speaches in WSL:

```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "cd /home/thassiov/echo && docker compose up -d speaches"'
```

Verify Speaches is running:
```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "docker ps"'
```

**Important:** Speaches runs inside WSL2's Docker, which has its own network. To expose port 8000 to the Windows host (and thus the network), we need port forwarding.

### 3. Configure Windows Port Forwarding

WSL2 Docker binds to WSL's internal network, not the Windows host. We need `netsh` port forwarding:

```bash
# Get WSL IP
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e hostname -I'
# Returns something like: 172.17.249.18

# Add port forward (run once, persists across reboots)
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'powershell -Command "Start-Process netsh -ArgumentList \"interface portproxy add v4tov4 listenport=8000 listenaddress=0.0.0.0 connectport=8000 connectaddress=172.17.249.18\" -Verb RunAs -Wait"'

# Add firewall rule (run once)
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'powershell -Command "New-NetFirewallRule -DisplayName \"Speaches 8000\" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow"'

# Verify port forwarding
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'netsh interface portproxy show all'
```

**Note:** If WSL IP changes (after WSL restart), you need to update the port forward:
```bash
# Delete old rule
netsh interface portproxy delete v4tov4 listenport=8000 listenaddress=0.0.0.0

# Add new rule with current WSL IP
netsh interface portproxy add v4tov4 listenport=8000 listenaddress=0.0.0.0 connectport=8000 connectaddress=<NEW_WSL_IP>
```

### 4. Verify Speaches is Reachable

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

### tests/e2e/docker-compose.local-broker.yml

```yaml
version: "3.8"

services:
  postgres:
    image: postgres:16-alpine
    container_name: echo-local-postgres
    environment:
      POSTGRES_USER: echo
      POSTGRES_PASSWORD: echo
      POSTGRES_DB: echo
    ports:
      - "5433:5432"  # Non-standard port to avoid conflicts
    volumes:
      - echo-postgres-data:/var/lib/postgresql/data
      - ../../broker/schema.sql:/docker-entrypoint-initdb.d/01-schema.sql:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U echo"]
      interval: 5s
      timeout: 5s
      retries: 5

  broker:
    build:
      context: ../..
      dockerfile: broker/Dockerfile
    container_name: echo-local-broker
    environment:
      ECHO_BROKER_DATABASE_URL: postgresql://echo:echo@postgres:5432/echo
      ECHO_BROKER_STORAGE_PATH: /storage
      ECHO_BROKER_LOG_LEVEL: DEBUG
    ports:
      - "8080:8080"
    volumes:
      - echo-storage:/storage
    depends_on:
      postgres:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 10s
      timeout: 5s
      retries: 3

volumes:
  echo-postgres-data:
  echo-storage:
```

### gaming-pc: /home/thassiov/echo/docker-compose.yml

```yaml
version: "3.8"

services:
  speaches:
    image: ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1
    container_name: speaches
    runtime: nvidia
    environment:
      - NVIDIA_VISIBLE_DEVICES=all
    ports:
      - "8000:8000"
    volumes:
      - worker_hf_cache:/home/ubuntu/.cache/huggingface/hub
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8000/health"]
      interval: 30s
      timeout: 10s
      retries: 3

volumes:
  worker_hf_cache:
    external: true  # Pre-populated with models
```

### gaming-pc: /home/thassiov/echo/docker-compose.override.yml

```yaml
# Override for testing - disable echo-worker, expose speaches
services:
  echo-worker:
    profiles:
      - disabled  # Don't start worker (running on portus instead)

  speaches:
    ports:
      - "8000:8000"
    volumes:
      - worker_hf_cache:/home/ubuntu/.cache/huggingface/hub
```

---

## Testing

### Run E2E Tests

```bash
cd /storage/dev/personal/echo
source .venv/bin/activate

ECHO_BROKER_URL="http://localhost:8080" \
ECHO_WORKER_METRICS_URL="http://localhost:9090" \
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
# Stop worker
pkill -f "worker.main"

# Stop Docker containers
cd /storage/dev/personal/echo/tests/e2e
docker compose -f docker-compose.local-broker.yml down
```

### Stop Speaches on gaming-pc

```bash
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 'wsl -d Ubuntu -e bash -lc "cd /home/thassiov/echo && docker compose down"'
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
cd /storage/dev/personal/echo/tests/e2e
docker compose -f docker-compose.local-broker.yml down -v
```
