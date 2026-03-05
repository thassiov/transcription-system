# Echo Transcription System - Pre-Deployment Plan

## Overview

This document tracks the remaining work to get the Echo transcription system fully operational.

## Current State (as of 2026-03-04)

### Worker Stack (gaming-pc) - Partially Working

| Container | Image | Size | Status |
|-----------|-------|------|--------|
| speaches | `ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1` | 8.6GB | Running, healthy |
| pyannote | `worker-pyannote:latest` (local build) | 41.2GB | Running, responds OK (healthcheck shows unhealthy) |
| worker | `worker-worker:latest` (local build) | 198MB | Running, responds OK |

**What works:**
- Transcription via `/transcribe` endpoint
- Diarization (speaker identification)
- VAD analysis via Speaches built-in endpoint
- Health checks via `/health`

**What's missing:**
- Real-time progress during transcription (VAD info collected but not used for progress)
- Images not pushed to registry (rebuilt locally each time)

### Orchestrator - NOT DEPLOYED

The orchestrator LXC container does not exist yet. The deployment plan is written (`docs/deployment-plan.md`) but not executed.

**What's needed:**
- Create LXC via Terraform
- Provision via Ansible
- Apply database schema
- Configure watch directories

### Database - NOT CONFIGURED

The `transcription` database does not exist on `postgres.grid.local`.

**What's needed:**
- Create database and user
- Apply schema from `shared/schema.sql`
- Store credentials

---

## Outstanding Tasks

### High Priority

1. **Make VAD progress estimation work**
   - VAD segments are collected but not used for progress tracking
   - See `docs/progress-estimation-plan.md` for detailed options
   - Recommended: Start with Option A (enhanced logging), consider Option C later

2. **Deploy orchestrator LXC**
   - Run Terraform to create CT 119 on pve-personal
   - Run Ansible playbook to provision
   - Verify dashboard at http://transcription-orchestrator.grid.local:8080

3. **Apply database schema**
   - Create `transcription` database on postgres.grid.local
   - Create user with password (store in credentials)
   - Apply `shared/schema.sql`

4. **Test orchestrator -> worker E2E flow**
   - Drop file in watch directory
   - Verify orchestrator detects and sends to worker
   - Verify transcription completes
   - Verify output written and job tracked in database

### Medium Priority

5. **Push pyannote image to local registry**
   - Current: 41GB image built locally on gaming-pc
   - Problem: Rebuilding downloads model every time
   - Solution: Push to `docker-registry.grid.local` for reuse
   - Command: `docker tag worker-pyannote docker-registry.grid.local/echo/pyannote:latest && docker push ...`

6. **Push worker image to local registry**
   - Smaller (198MB) but still good to have in registry
   - Enables faster deployments and rollbacks

### Low Priority

7. **Fix docker healthchecks showing unhealthy**
   - Containers respond OK but docker shows "unhealthy"
   - Likely stale healthcheck or timing issue
   - Not blocking, just cosmetic

---

## File Locations

### Deployment Plans
- `docs/deployment-plan.md` - Full deployment plan (Terraform, Ansible, config)
- `docs/progress-estimation-plan.md` - VAD/progress estimation options and implementation

### Worker Code
- `worker/server.py` - Main worker coordinator (Flask app)
- `worker/docker-compose.yml` - 3-container stack (worker, speaches, pyannote)
- `worker/Dockerfile` - Worker image build

### Pyannote Server
- `pyannote-server/server.py` - Diarization service
- `pyannote-server/Dockerfile` - Pyannote image (includes model download)

### Orchestrator Code
- `orchestrator/watcher.py` - Main orchestrator loop
- `orchestrator/client.py` - HTTP client for worker
- `orchestrator/dashboard.py` - Web UI
- `orchestrator/jobs.py` - Job management

### Shared/Database
- `shared/schema.sql` - PostgreSQL schema
- `shared/models.py` - SQLAlchemy models
- `shared/db.py` - Database connection

### Tests
- `tests/test_e2e.py` - End-to-end tests (uses mock services)
- `tests/docker-compose.test.yml` - Test stack with mocks

---

## Deployment Sequence

### Phase 1: Database
```bash
# On postgres.grid.local
psql -U postgres
CREATE DATABASE transcription;
CREATE USER transcription WITH PASSWORD '<password>';
GRANT ALL PRIVILEGES ON DATABASE transcription TO transcription;
\c transcription
GRANT ALL ON SCHEMA public TO transcription;

# Apply schema
psql -h postgres.grid.local -U transcription -d transcription -f shared/schema.sql
```

### Phase 2: Worker (already done, but for reference)
```bash
# On gaming-pc WSL
cd /home/thassiov/echo/worker
echo "HF_TOKEN=<token>" > .env
docker compose up -d
```

### Phase 3: Orchestrator
```bash
# From grid.local repo
cd terraform
terraform apply -target=proxmox_virtual_environment_container.transcription_orchestrator

# Then Ansible
cd ../ansible
ansible-playbook playbooks/transcription-orchestrator.yml
```

### Phase 4: Integration Test
```bash
# Drop a test file
cp /path/to/test.mp3 /mnt/media/recordings/

# Watch orchestrator logs
ssh transcription-orchestrator journalctl -u transcription-orchestrator -f

# Check worker logs
ssh gaming-pc "wsl --cd /home/thassiov/echo/worker docker compose logs -f worker"
```

---

## Container Registry Plan

### Current State
- Images built locally on gaming-pc
- No registry configured
- Pyannote image is 41GB (includes model)

### Target State
- Push images to `docker-registry.grid.local`
- Pull instead of build on deployment
- Faster deployments, easier rollbacks

### Images to Push

| Image | Tag | Size | Notes |
|-------|-----|------|-------|
| `echo/pyannote` | `latest` | ~41GB | Includes pyannote model |
| `echo/worker` | `latest` | ~200MB | Coordinator only |
| speaches | N/A | 8.6GB | Use upstream image, don't cache |

### Commands
```bash
# Tag for registry
docker tag worker-pyannote:latest docker-registry.grid.local/echo/pyannote:latest
docker tag worker-worker:latest docker-registry.grid.local/echo/worker:latest

# Push
docker push docker-registry.grid.local/echo/pyannote:latest
docker push docker-registry.grid.local/echo/worker:latest

# Update docker-compose to use registry images
# image: docker-registry.grid.local/echo/pyannote:latest
```

---

## Progress Estimation Summary

See `docs/progress-estimation-plan.md` for full details.

**Current:** VAD runs and logs segment info, but no real-time progress during transcription.

**Options:**
1. **Option A (Recommended):** Enhanced logging only - "Detected 12.7s of speech, transcribing..."
2. **Option B:** Streaming + sync - Real-time progress but doubles processing time
3. **Option C:** Streaming + VAD reconstruction - Real-time progress, single call, but loses word timestamps
4. **Option D:** Time-based estimation - Inaccurate, feels fake

**Next step:** Implement Option A (enhance logging/status), then consider Option C if real-time needed.

---

## Quick Reference

### Service URLs (when deployed)

| Service | URL | Purpose |
|---------|-----|---------|
| Worker | http://gaming-pc.grid.local:9000 | Transcription API |
| Orchestrator Dashboard | http://transcription-orchestrator.grid.local:8080 | Web UI |
| Database | postgres.grid.local:5432/transcription | Job tracking |

### SSH Access

```bash
# Gaming PC (Windows/WSL)
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158
wsl --cd /home/thassiov/echo/worker docker compose logs -f

# Orchestrator (when deployed)
ssh -i ~/.ssh/marshal marshal@transcription-orchestrator.grid.local
journalctl -u transcription-orchestrator -f
```

### Health Checks

```bash
# Worker
curl http://10.0.0.158:9000/health

# Orchestrator (when deployed)
curl http://10.0.0.66:8080/health
```

---

## Notes for Next Session

1. This session focused on getting VAD working via Speaches' built-in endpoint
2. Removed the separate vad-server container (not needed)
3. VAD is called and logged, but progress tracking not fully integrated
4. Worker stack is functional for transcription + diarization
5. Orchestrator deployment is planned but not executed
6. All changes committed to git (2 commits ahead of origin/main)
