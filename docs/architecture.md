# Echo Distributed Transcription System

## Overview

Echo is a distributed audio transcription system that queues jobs, processes them via a GPU-powered worker, and stores results in PostgreSQL.

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                              GRID.LOCAL NETWORK                                 │
│                                  10.0.0.0/24                                    │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│    ┌──────────────┐         ┌──────────────┐         ┌──────────────────────┐  │
│    │   CLIENT     │         │    BROKER    │         │      WORKER          │  │
│    │              │  HTTP   │              │  Queue  │                      │  │
│    │  curl/app    ├────────►│ echo.grid.   ├────────►│  gaming-pc           │  │
│    │              │         │ local:8080   │ (PG)    │  10.0.0.158          │  │
│    └──────────────┘         └──────┬───────┘         └──────────┬───────────┘  │
│                                    │                            │              │
│                                    │ SQL                        │ HTTP         │
│                                    ▼                            ▼              │
│                             ┌──────────────┐            ┌───────────────┐      │
│                             │  POSTGRESQL  │            │   SPEACHES    │      │
│                             │              │            │               │      │
│                             │ postgres.    │            │  GPU-powered  │      │
│                             │ grid.local   │            │  Whisper ASR  │      │
│                             │ :5432        │            │  :9000        │      │
│                             └──────────────┘            └───────────────┘      │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## Component Architecture

### 1. The Broker (echo.grid.local / 10.0.0.66)

The broker is a FastAPI application running on LXC container 119. It's the central coordinator.

```
┌─────────────────────────────────────────────────────────────────┐
│                    LXC 119 - ECHO BROKER                        │
│                      10.0.0.66                                  │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │                    SYSTEMD                              │   │
│   │              echo-broker.service                        │   │
│   └─────────────────────────┬───────────────────────────────┘   │
│                             │                                   │
│                             ▼                                   │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │                  FASTAPI APP                            │   │
│   │                   :8080                                 │   │
│   │                                                         │   │
│   │  Endpoints:                                             │   │
│   │  ├── POST /jobs          Create transcription job       │   │
│   │  ├── GET  /jobs/{id}     Get job status/results         │   │
│   │  ├── GET  /health        Health check                   │   │
│   │  └── GET  /metrics       Prometheus metrics             │   │
│   │                                                         │   │
│   │  Queue: PGQueuer (PostgreSQL-backed)                    │   │
│   │  Storage: /opt/echo/storage/ (audio files)              │   │
│   └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│   Files:                                                        │
│   ├── /opt/echo/              Application code + venv           │
│   ├── /opt/echo/.env          Database credentials              │
│   ├── /var/log/echo/          JSON application logs             │
│   └── /etc/alloy/config.alloy Observability agent               │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**What it does:**
1. Accepts audio file uploads via HTTP
2. Stores files locally
3. Creates job entries in PostgreSQL
4. Enqueues jobs via PGQueuer (uses PostgreSQL as the queue)
5. Returns job status and results to clients

---

### 2. The Worker (gaming-pc / 10.0.0.158)

The worker runs as a Docker container on gaming-pc (Windows + WSL2), consuming jobs from the queue.

```
┌─────────────────────────────────────────────────────────────────┐
│                 GAMING-PC (Windows + WSL2)                      │
│                      10.0.0.158                                 │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │                    WSL2 - Ubuntu                        │   │
│   │                                                         │   │
│   │   ┌───────────────────────────────────────────────┐     │   │
│   │   │              DOCKER ENGINE                    │     │   │
│   │   │                                               │     │   │
│   │   │   ┌─────────────────┐   ┌─────────────────┐   │     │   │
│   │   │   │  echo-worker    │   │   speaches      │   │     │   │
│   │   │   │                 │   │                 │   │     │   │
│   │   │   │  PGQueuer       │──►│  Whisper API    │   │     │   │
│   │   │   │  Consumer       │   │  :9000          │   │     │   │
│   │   │   │                 │   │                 │   │     │   │
│   │   │   │  Metrics :9090  │   │  GPU: RTX 3060  │   │     │   │
│   │   │   └────────┬────────┘   └─────────────────┘   │     │   │
│   │   │            │                                  │     │   │
│   │   │            │ worker_default network           │     │   │
│   │   └────────────┼──────────────────────────────────┘     │   │
│   │                │                                        │   │
│   └────────────────┼────────────────────────────────────────┘   │
│                    │                                            │
│                    ▼ :9091 (host port)                          │
│              [Windows Firewall blocks external access]          │
│                                                                 │
│   Files (in WSL):                                               │
│   ├── ~/echo-worker/docker-compose.yml                          │
│   └── ~/echo-worker/.env                                        │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**What it does:**
1. Polls PostgreSQL queue via PGQueuer
2. Fetches audio file from broker
3. Sends audio to Speaches (local Whisper API)
4. Speaches transcribes using GPU (RTX 3060)
5. Worker writes results back to PostgreSQL
6. Updates job status

---

### 3. The Database (postgres.grid.local / 10.0.0.100)

PostgreSQL serves dual purposes: data storage AND job queue.

```
┌─────────────────────────────────────────────────────────────────┐
│                    POSTGRESQL SERVER                            │
│                postgres.grid.local:5432                         │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│   Database: echo                                                │
│                                                                 │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │                 APPLICATION TABLES                      │   │
│   │                                                         │   │
│   │  files          │ Audio file metadata                   │   │
│   │  job_metadata   │ Job configuration (language, etc)     │   │
│   │  job_progress   │ Processing progress tracking          │   │
│   │  job_results    │ Transcription output + segments       │   │
│   └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │                  PGQUEUER TABLES                        │   │
│   │                                                         │   │
│   │  pgqueuer_jobs           │ Job queue entries            │   │
│   │  pgqueuer_statistics     │ Queue metrics                │   │
│   │  pgqueuer_schedules      │ Scheduled jobs               │   │
│   │                                                         │   │
│   │  + Functions for LISTEN/NOTIFY                          │   │
│   └─────────────────────────────────────────────────────────┘   │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**PGQueuer** uses PostgreSQL's LISTEN/NOTIFY for real-time job dispatch - no external message broker needed!

---

## Job Flow

Here's how a transcription request flows through the system:

```
┌────────┐      ┌────────────┐      ┌────────────┐      ┌────────────┐      ┌──────────┐
│ CLIENT │      │   BROKER   │      │ POSTGRESQL │      │   WORKER   │      │ SPEACHES │
└───┬────┘      └─────┬──────┘      └─────┬──────┘      └─────┬──────┘      └────┬─────┘
    │                 │                   │                   │                  │
    │ POST /jobs      │                   │                   │                  │
    │ + audio file    │                   │                   │                  │
    ├────────────────►│                   │                   │                  │
    │                 │                   │                   │                  │
    │                 │ Store file        │                   │                  │
    │                 │ locally           │                   │                  │
    │                 │                   │                   │                  │
    │                 │ INSERT job        │                   │                  │
    │                 ├──────────────────►│                   │                  │
    │                 │                   │                   │                  │
    │                 │ ENQUEUE           │                   │                  │
    │                 ├──────────────────►│                   │                  │
    │                 │                   │                   │                  │
    │  202 Accepted   │                   │ NOTIFY            │                  │
    │  job_id: 123    │                   ├──────────────────►│                  │
    │◄────────────────┤                   │                   │                  │
    │                 │                   │                   │                  │
    │                 │                   │ DEQUEUE job       │                  │
    │                 │                   │◄──────────────────┤                  │
    │                 │                   │                   │                  │
    │                 │ GET /files/{id}   │                   │                  │
    │                 │◄──────────────────┼───────────────────┤                  │
    │                 │                   │                   │                  │
    │                 │ audio file bytes  │                   │                  │
    │                 ├───────────────────┼──────────────────►│                  │
    │                 │                   │                   │                  │
    │                 │                   │                   │ POST /transcribe │
    │                 │                   │                   ├─────────────────►│
    │                 │                   │                   │                  │
    │                 │                   │                   │    (GPU work)    │
    │                 │                   │                   │       ~~~        │
    │                 │                   │                   │                  │
    │                 │                   │                   │ transcript JSON  │
    │                 │                   │                   │◄─────────────────┤
    │                 │                   │                   │                  │
    │                 │                   │ UPDATE results    │                  │
    │                 │                   │◄──────────────────┤                  │
    │                 │                   │                   │                  │
    │                 │                   │ Mark COMPLETE     │                  │
    │                 │                   │◄──────────────────┤                  │
    │                 │                   │                   │                  │
    │ GET /jobs/123   │                   │                   │                  │
    ├────────────────►│                   │                   │                  │
    │                 │ SELECT            │                   │                  │
    │                 ├──────────────────►│                   │                  │
    │                 │◄──────────────────┤                   │                  │
    │                 │                   │                   │                  │
    │  200 OK         │                   │                   │                  │
    │  transcript     │                   │                   │                  │
    │◄────────────────┤                   │                   │                  │
    │                 │                   │                   │                  │
```

---

## Observability Stack

All metrics and logs flow to the central monitoring infrastructure:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           OBSERVABILITY FLOW                                    │
└─────────────────────────────────────────────────────────────────────────────────┘

     ECHO LXC (10.0.0.66)                         MONITORING (10.0.0.30)
    ┌─────────────────────────┐                  ┌─────────────────────────┐
    │                         │                  │                         │
    │  ┌─────────────────┐    │                  │   ┌─────────────────┐   │
    │  │  ECHO BROKER    │    │   scrape/push    │   │   PROMETHEUS    │   │
    │  │                 │    │                  │   │     :9090       │   │
    │  │  /metrics ──────┼────┼─────────────────►│   │                 │   │
    │  │  :8080          │    │                  │   │  Stores:        │   │
    │  └─────────────────┘    │                  │   │  - job counts   │   │
    │                         │                  │   │  - queue depth  │   │
    │  ┌─────────────────┐    │                  │   │  - latencies    │   │
    │  │     ALLOY       │    │                  │   │  - node stats   │   │
    │  │                 │    │                  │   └─────────────────┘   │
    │  │  Collects:      │    │   remote_write   │                         │
    │  │  - node metrics ├────┼─────────────────►│   ┌─────────────────┐   │
    │  │  - broker metrics    │                  │   │      LOKI       │   │
    │  │  - journal logs │    │                  │   │     :3100       │   │
    │  │  - file logs    │    │   push           │   │                 │   │
    │  │    (/var/log/   ├────┼─────────────────►│   │  Stores:        │   │
    │  │     echo/*.log) │    │                  │   │  - broker logs  │   │
    │  └─────────────────┘    │                  │   │  - systemd logs │   │
    │                         │                  │   └─────────────────┘   │
    └─────────────────────────┘                  │                         │
                                                 │   ┌─────────────────┐   │
     GAMING-PC (10.0.0.158)                      │   │    GRAFANA      │   │
    ┌─────────────────────────┐                  │   │     :3000       │   │
    │                         │                  │   │                 │   │
    │  ┌─────────────────┐    │   (blocked)      │   │  Dashboards     │   │
    │  │  ECHO WORKER    │    │       X          │   │  Alerts         │   │
    │  │                 │    │                  │   └─────────────────┘   │
    │  │  /metrics ──────┼────┼ ─ ─ ─ ─ ─ ─ ─ ─►│                         │
    │  │  :9091          │    │                  │                         │
    │  │                 │    │  Windows FW      │                         │
    │  └─────────────────┘    │  blocks this     │                         │
    │                         │                  │                         │
    └─────────────────────────┘                  └─────────────────────────┘
```

### Alloy Configuration

Alloy on the broker collects multiple data sources:

```
┌─────────────────────────────────────────────────────────────────┐
│                    ALLOY PIPELINE                               │
│                  /etc/alloy/config.alloy                        │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│   METRICS SOURCES                      METRICS DESTINATION      │
│   ┌─────────────────────┐              ┌──────────────────┐     │
│   │ prometheus.exporter │              │ prometheus.      │     │
│   │ .unix "node"        ├─────────────►│ remote_write     │     │
│   │ (CPU, mem, disk)    │              │                  │     │
│   └─────────────────────┘              │ http://10.0.0.30 │     │
│                                        │ :9090/api/v1/    │     │
│   ┌─────────────────────┐              │ write            │     │
│   │ prometheus.scrape   ├─────────────►│                  │     │
│   │ "echo_broker"       │              └──────────────────┘     │
│   │ localhost:8080      │                                       │
│   └─────────────────────┘                                       │
│                                                                 │
│   LOG SOURCES                          LOG DESTINATION          │
│   ┌─────────────────────┐              ┌──────────────────┐     │
│   │ loki.source.journal │              │ loki.write       │     │
│   │ (systemd logs)      ├─────────────►│                  │     │
│   │ host: "echo"        │              │ http://10.0.0.30 │     │
│   └─────────────────────┘              │ :3100/loki/api/  │     │
│                                        │ v1/push          │     │
│   ┌─────────────────────┐              │                  │     │
│   │ loki.source.file    │   process    │                  │     │
│   │ /var/log/echo/*.log ├────────────► │                  │     │
│   │                     │   (parse     │                  │     │
│   │ job: "echo-broker"  │    JSON)     │                  │     │
│   └─────────────────────┘              └──────────────────┘     │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

---

## DNS Resolution

OPNsense Unbound provides DNS for grid.local:

```
┌─────────────────────────────────────────────────────────────────┐
│                    OPNSENSE UNBOUND DNS                         │
│                       10.0.0.1:53                               │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│   Host Overrides:                                               │
│                                                                 │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │  Hostname                    IP            Status       │   │
│   ├─────────────────────────────────────────────────────────┤   │
│   │  echo.grid.local          → 10.0.0.66     ✓ enabled     │   │
│   │  postgres.grid.local      → 10.0.0.100    ✓ enabled     │   │
│   │  prometheus.grid.local    → 10.0.0.30     ✓ enabled     │   │
│   │  transcription-orch...    → 10.0.0.66     ✗ disabled    │   │
│   │  ...                                                    │   │
│   └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│   Note: gaming-pc has DHCP/DNS mismatch issue                   │
│         DNS says 10.0.0.105, DHCP gives 10.0.0.158              │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

---

## Ansible Automation

Three roles were created for repeatable deployment:

```
/storage/dev/personal/grid.local/ansible/
├── inventory/
│   └── hosts.yml                 # echo host definition
│
├── roles/
│   ├── echo-database/
│   │   ├── files/
│   │   │   └── schema.sql        # Full PGQueuer schema
│   │   ├── defaults/main.yml     # DB connection settings
│   │   └── tasks/main.yml        # Apply schema
│   │
│   ├── echo-broker/
│   │   ├── defaults/main.yml     # All configurable vars
│   │   ├── handlers/main.yml     # restart broker, restart alloy
│   │   ├── tasks/
│   │   │   ├── main.yml          # Full deployment
│   │   │   └── alloy.yml         # Observability setup
│   │   └── templates/
│   │       ├── echo-broker.env.j2
│   │       ├── echo-broker.service.j2
│   │       └── alloy-config.alloy.j2
│   │
│   └── echo-worker/
│       └── (Docker deployment for gaming-pc)
│
└── playbooks/
    ├── echo.yml                  # Full deployment
    ├── echo-broker.yml           # Broker only
    └── echo-worker.yml           # Worker only
```

**Deployment command:**
```bash
cd /storage/dev/personal/grid.local/ansible
ansible-playbook playbooks/echo.yml
```

---

## Physical Infrastructure

Where everything actually runs:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                              HOMELAB RACK                                       │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│   ┌─────────────────────────────────────────────────────────────────────────┐   │
│   │  PVE-GATEWAY (Proxmox VE)                                               │   │
│   │  └── VM 100: OPNsense (router, DHCP, DNS)                               │   │
│   └─────────────────────────────────────────────────────────────────────────┘   │
│                                                                                 │
│   ┌─────────────────────────────────────────────────────────────────────────┐   │
│   │  PVE-PERSONAL (Proxmox VE)                                              │   │
│   │  ├── LXC 119: echo ◄───────────────── BROKER RUNS HERE                  │   │
│   │  ├── LXC xxx: postgres                                                  │   │
│   │  ├── LXC xxx: prometheus + loki + grafana                               │   │
│   │  └── ...                                                                │   │
│   └─────────────────────────────────────────────────────────────────────────┘   │
│                                                                                 │
│   ┌─────────────────────────────────────────────────────────────────────────┐   │
│   │  GAMING-PC (Windows 11 + WSL2)                                          │   │
│   │  ├── RTX 3060 GPU                                                       │   │
│   │  ├── Docker (in WSL2)                                                   │   │
│   │  │   ├── echo-worker ◄───────────────  WORKER RUNS HERE                 │   │
│   │  │   └── speaches (Whisper API)                                         │   │
│   │  └── ...                                                                │   │
│   └─────────────────────────────────────────────────────────────────────────┘   │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## Verification Commands

```bash
# Check broker health
curl http://echo.grid.local:8080/health | jq

# Check Prometheus targets
curl -s http://10.0.0.30:9090/api/v1/targets | \
  jq '.data.activeTargets[] | select(.labels.job | contains("echo"))'

# Query recent logs from Loki
curl -s 'http://10.0.0.30:3100/loki/api/v1/query' \
  --data-urlencode 'query={job="echo-broker"} | limit 5' | jq

# Check Alloy status on broker
ssh marshal@echo.grid.local "sudo systemctl status alloy"

# Check worker container
ssh -i ~/.ssh/id_rsa 'thassio victor'@10.0.0.158 \
  'wsl -d Ubuntu -e bash -lc "docker ps | grep echo"'
```

---

## Summary

| Component | Location | Port | Status |
|-----------|----------|------|--------|
| **Broker** | echo.grid.local (LXC 119) | 8080 | Running |
| **Worker** | gaming-pc Docker | 9091 | Running |
| **Database** | postgres.grid.local | 5432 | Connected |
| **Speaches** | gaming-pc Docker | 9000 | Running |
| **Alloy** | echo LXC | 12345 | Shipping metrics + logs |
| **Prometheus** | 10.0.0.30 | 9090 | Scraping broker |
| **Loki** | 10.0.0.30 | 3100 | Receiving logs |
