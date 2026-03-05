# Transcription System Deployment Plan

## Overview

Deploy the transcription system across two hosts:
- **Orchestrator**: LXC container on `pve-personal` (grid.local infrastructure)
- **Worker Stack**: Docker Compose on `gaming-pc` (Windows/WSL with NVIDIA GPU)

## Architecture

```
                         grid.local (10.0.0.0/24)
    ┌─────────────────────────────────────────────────────────────────┐
    │                                                                 │
    │  pve-personal (10.0.0.12)                                       │
    │  ┌─────────────────────────────────────────────────────────┐    │
    │  │  LXC 119: transcription-orchestrator (10.0.0.66)        │    │
    │  │  ├── Dashboard: :8080                                   │    │
    │  │  ├── Watches: /mnt/media (bind mount from pve host)     │    │
    │  │  └── Database: postgres.grid.local:5432                 │    │
    │  └─────────────────────────────────────────────────────────┘    │
    │                              │                                  │
    │                              │ HTTP POST /transcribe            │
    │                              ▼                                  │
    │  gaming-pc (10.0.0.105) ─────────────────────────────────────   │
    │  ┌─────────────────────────────────────────────────────────┐    │
    │  │  WSL2 + Docker Desktop                                  │    │
    │  │  ┌─────────────────────────────────────────────────────┐│    │
    │  │  │  transcription-worker (:9000)                       ││    │
    │  │  │  ├── speaches (Whisper STT)                         ││    │
    │  │  │  └── pyannote (diarization)                         ││    │
    │  │  └─────────────────────────────────────────────────────┘│    │
    │  │  GPU: NVIDIA GTX 1650 (4GB VRAM)                        │    │
    │  └─────────────────────────────────────────────────────────┘    │
    │                                                                 │
    │  postgres (10.0.0.100)                                          │
    │  └── Database: transcription                                    │
    │                                                                 │
    └─────────────────────────────────────────────────────────────────┘
```

## Reserved Infrastructure

From `infrastructure.json`:

| Component | IP | DNS | PVE Host | CT ID |
|-----------|-----|-----|----------|-------|
| Orchestrator | 10.0.0.66 | transcription-orchestrator.grid.local | pve-personal | 119 (new) |
| Worker | 10.0.0.105 | gaming-pc.grid.local | N/A (Windows) | N/A |
| Database | 10.0.0.100 | postgres.grid.local | pve-personal | 109 |

## Phase 1: Database Setup

### 1.1 Create PostgreSQL Database

On `postgres.grid.local`:

```sql
-- Create database and user
CREATE DATABASE transcription;
CREATE USER transcription WITH PASSWORD '<generate-secure-password>';
GRANT ALL PRIVILEGES ON DATABASE transcription TO transcription;

-- Connect to transcription db and set up schema
\c transcription
GRANT ALL ON SCHEMA public TO transcription;
```

Store credentials in `~/.config/grid/credentials.env`:
```bash
TRANSCRIPTION_DB_PASSWORD=<password>
```

### 1.2 Apply Schema

```bash
# From transcription-system repo
psql -h postgres.grid.local -U transcription -d transcription -f shared/schema.sql
```

---

## Phase 2: Orchestrator Deployment (LXC)

### 2.1 Terraform - Create LXC Container

Add to `terraform/pve-personal.tf`:

```hcl
# -----------------------------------------------------------------------------
# CT 119: transcription-orchestrator — Audio transcription orchestrator
# -----------------------------------------------------------------------------
resource "proxmox_virtual_environment_container" "transcription_orchestrator" {
  provider = proxmox.pve_personal

  node_name = "personal"
  vm_id     = 119

  unprivileged  = false  # privileged — Docker + bind mounts
  start_on_boot = true
  started       = true

  cpu {
    cores = 2
  }

  memory {
    dedicated = 2048
    swap      = 1024
  }

  features {
    nesting = true
    keyctl  = true
  }

  disk {
    datastore_id = "storage-ssd-sdb4"
    size         = 8
  }

  initialization {
    hostname = "transcription-orchestrator"

    dns {
      servers = ["10.0.0.1"]
    }

    ip_config {
      ipv4 {
        address = "10.0.0.66/24"
        gateway = "10.0.0.1"
      }
    }
  }

  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  # Bind mount for media files (read-only)
  mount_point {
    volume    = "/mnt/sda-storage/media"
    path      = "/mnt/media"
    read_only = true
  }

  # Bind mount for transcription output
  mount_point {
    volume = "/mnt/sda-storage/transcriptions"
    path   = "/mnt/output"
  }

  operating_system {
    template_file_id = "storage-ssd-sdb4:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
    type             = "debian"
  }

  lifecycle {
    ignore_changes = [
      description,
      operating_system,
    ]
  }
}
```

### 2.2 Update Ansible Inventory

Add to `ansible/inventory/hosts.yml` under `lxc_personal`:

```yaml
            transcription-orchestrator:
              ansible_host: 10.0.0.66   # LXC 119 - Transcription orchestrator
```

### 2.3 Create Ansible Role

Create `ansible/roles/transcription-orchestrator/`:

```
transcription-orchestrator/
├── defaults/
│   └── main.yml
├── handlers/
│   └── main.yml
├── tasks/
│   └── main.yml
├── templates/
│   ├── config.yaml.j2
│   └── transcription-orchestrator.service.j2
└── files/
```

#### `defaults/main.yml`
```yaml
---
transcription_install_dir: /opt/transcription-orchestrator
transcription_config_dir: /etc/transcription
transcription_data_dir: /var/lib/transcription
transcription_log_dir: /var/log/transcription

# Worker connection
transcription_worker_url: "http://gaming-pc.grid.local:9000"
transcription_worker_timeout: 3600

# Database
transcription_db_host: postgres.grid.local
transcription_db_port: 5432
transcription_db_name: transcription
transcription_db_user: transcription
# transcription_db_password: loaded from credentials

# Watch directories
transcription_watch_dirs:
  - /mnt/media/recordings
  - /mnt/media/meetings

transcription_output_dir: /mnt/output

# Poll interval
transcription_poll_interval: 30

# Dashboard
transcription_dashboard_port: 8080
```

#### `tasks/main.yml`
```yaml
---
# Transcription orchestrator deployment

- name: Install Python and dependencies
  apt:
    name:
      - python3
      - python3-pip
      - python3-venv
      - ffmpeg
    state: present
    update_cache: true

- name: Create transcription user
  user:
    name: transcription
    system: true
    home: "{{ transcription_install_dir }}"
    shell: /usr/sbin/nologin

- name: Create directories
  file:
    path: "{{ item }}"
    state: directory
    owner: transcription
    group: transcription
    mode: "0755"
  loop:
    - "{{ transcription_install_dir }}"
    - "{{ transcription_config_dir }}"
    - "{{ transcription_data_dir }}"
    - "{{ transcription_log_dir }}"

- name: Create Python virtual environment
  command: python3 -m venv {{ transcription_install_dir }}/venv
  args:
    creates: "{{ transcription_install_dir }}/venv"
  become_user: transcription

- name: Install orchestrator package
  pip:
    name: "{{ transcription_install_dir }}/orchestrator"
    virtualenv: "{{ transcription_install_dir }}/venv"
    state: present
  become_user: transcription
  notify: Restart transcription-orchestrator

# Alternative: Copy files directly if not using pip install
- name: Copy orchestrator code
  copy:
    src: orchestrator/
    dest: "{{ transcription_install_dir }}/orchestrator/"
    owner: transcription
    group: transcription
    mode: "0644"
  notify: Restart transcription-orchestrator

- name: Install requirements
  pip:
    requirements: "{{ transcription_install_dir }}/orchestrator/requirements.txt"
    virtualenv: "{{ transcription_install_dir }}/venv"
  become_user: transcription

- name: Deploy configuration
  template:
    src: config.yaml.j2
    dest: "{{ transcription_config_dir }}/config.yaml"
    owner: transcription
    group: transcription
    mode: "0640"
  notify: Restart transcription-orchestrator

- name: Deploy systemd service
  template:
    src: transcription-orchestrator.service.j2
    dest: /etc/systemd/system/transcription-orchestrator.service
    mode: "0644"
  notify:
    - Reload systemd
    - Restart transcription-orchestrator

- name: Enable and start service
  systemd:
    name: transcription-orchestrator
    enabled: true
    state: started
```

#### `templates/config.yaml.j2`
```yaml
# Transcription Orchestrator Configuration
# Managed by Ansible - do not edit manually

server:
  url: "{{ transcription_worker_url }}"
  timeout: {{ transcription_worker_timeout }}

directories:
  watch:
{% for dir in transcription_watch_dirs %}
    - "{{ dir }}"
{% endfor %}
  output: "{{ transcription_output_dir }}"
  extensions:
    - .mp3
    - .wav
    - .flac
    - .m4a
    - .ogg
    - .mp4
    - .mkv
    - .webm

poll:
  interval: {{ transcription_poll_interval }}
  file_stable_seconds: 5

database:
  enabled: true
  url: "postgresql://{{ transcription_db_user }}:{{ transcription_db_password }}@{{ transcription_db_host }}:{{ transcription_db_port }}/{{ transcription_db_name }}"

dashboard:
  enabled: true
  port: {{ transcription_dashboard_port }}
  host: "0.0.0.0"

logging:
  level: INFO
  format: json
```

#### `templates/transcription-orchestrator.service.j2`
```ini
[Unit]
Description=Transcription Orchestrator
After=network.target
Wants=network-online.target

[Service]
Type=simple
User=transcription
Group=transcription
WorkingDirectory={{ transcription_install_dir }}
Environment="ORCHESTRATOR_CONFIG={{ transcription_config_dir }}/config.yaml"
ExecStart={{ transcription_install_dir }}/venv/bin/python -m orchestrator.watcher
Restart=always
RestartSec=10

# Logging
StandardOutput=journal
StandardError=journal
SyslogIdentifier=transcription-orchestrator

# Security
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={{ transcription_data_dir }} {{ transcription_log_dir }} {{ transcription_output_dir }}
ReadOnlyPaths={{ transcription_config_dir }}

[Install]
WantedBy=multi-user.target
```

#### `handlers/main.yml`
```yaml
---
- name: Reload systemd
  systemd:
    daemon_reload: true

- name: Restart transcription-orchestrator
  systemd:
    name: transcription-orchestrator
    state: restarted
```

### 2.4 Create Playbook

Create `ansible/playbooks/transcription-orchestrator.yml`:

```yaml
---
# Transcription Orchestrator Deployment
#
# Usage:
#   ansible-playbook playbooks/transcription-orchestrator.yml

- name: Deploy Transcription Orchestrator
  hosts: transcription-orchestrator
  gather_facts: yes

  vars_files:
    - ../inventory/group_vars/credentials.yml

  pre_tasks:
    - name: Ensure host is reachable
      ping:

  roles:
    - role: common
      tags: [common]

    - role: ssh-access
      tags: [ssh]

    - role: observability
      tags: [observability]

    - role: transcription-orchestrator
      tags: [transcription, orchestrator]
```

### 2.5 Credentials

Create `ansible/inventory/group_vars/credentials.yml` (encrypted with ansible-vault):

```yaml
---
# Encrypted with: ansible-vault encrypt credentials.yml

transcription_db_password: "<password-from-phase-1>"
```

---

## Phase 3: Worker Deployment (Windows/WSL)

The worker runs on `gaming-pc` which is Windows with WSL2 and Docker Desktop.

### 3.1 Prerequisites on gaming-pc

1. **Docker Desktop** with WSL2 backend
2. **NVIDIA Container Toolkit** for GPU passthrough
3. **HuggingFace token** for pyannote models

### 3.2 Deployment Options

#### Option A: Manual Docker Compose (Simplest)

SSH to gaming-pc and run:

```bash
# Clone or copy the transcription-system repo
cd /path/to/transcription-system/worker

# Create .env file
cat > .env << 'EOF'
HF_TOKEN=<your-huggingface-token>
EOF

# Start the stack
docker compose up -d
```

#### Option B: Scheduled Task for Auto-Start

Create a Windows Scheduled Task that runs at startup:

```powershell
# PowerShell script: C:\Scripts\start-transcription-worker.ps1
wsl -d Ubuntu -e bash -c "cd /path/to/worker && docker compose up -d"
```

#### Option C: WSL systemd Service

If WSL has systemd enabled (`/etc/wsl.conf` with `[boot] systemd=true`):

```ini
# /etc/systemd/system/transcription-worker.service
[Unit]
Description=Transcription Worker Stack
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/path/to/transcription-system/worker
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down

[Install]
WantedBy=multi-user.target
```

### 3.3 Worker Configuration

The worker stack uses environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `HF_TOKEN` | (required) | HuggingFace token for pyannote |
| `SPEACHES_URL` | http://speaches:8000 | Internal (Docker network) |
| `PYANNOTE_URL` | http://pyannote:5000 | Internal (Docker network) |
| `PORT` | 9000 | Worker port (exposed to grid.local) |

### 3.4 Firewall Rules

On gaming-pc, ensure port 9000 is accessible from grid.local:

```powershell
# Allow inbound on port 9000
New-NetFirewallRule -DisplayName "Transcription Worker" `
  -Direction Inbound -Protocol TCP -LocalPort 9000 -Action Allow
```

---

## Phase 4: Observability Integration

### 4.1 Prometheus Scraping

Add to Prometheus config on `prometheus.monitoring.grid.local`:

```yaml
scrape_configs:
  - job_name: 'transcription-orchestrator'
    static_configs:
      - targets: ['transcription-orchestrator.grid.local:8080']
    metrics_path: /metrics

  - job_name: 'transcription-worker'
    static_configs:
      - targets: ['gaming-pc.grid.local:9000']
    metrics_path: /metrics
```

### 4.2 Promtail / Loki

Both services output JSON logs to stdout. Configure Promtail to scrape:

**Orchestrator** (systemd journal):
```yaml
scrape_configs:
  - job_name: transcription-orchestrator
    journal:
      matches:
        - _SYSTEMD_UNIT=transcription-orchestrator.service
    relabel_configs:
      - source_labels: ['__journal__systemd_unit']
        target_label: 'unit'
```

**Worker** (Docker logs on gaming-pc via Alloy):
Already configured - Alloy on gaming-pc ships Docker logs to Loki.

### 4.3 Grafana Dashboard

Import/create dashboard for:
- Transcription queue depth
- Processing times
- Error rates
- GPU utilization (worker)

---

## Phase 5: DNS Configuration

Add to OPNsense Unbound overrides:

| Hostname | IP |
|----------|-----|
| transcription-orchestrator.grid.local | 10.0.0.66 |
| transcription.grid.local | 10.0.0.66 (alias) |

---

## Deployment Checklist

### Pre-deployment
- [ ] Generate PostgreSQL password and store in credentials
- [ ] Obtain HuggingFace token for pyannote
- [ ] Verify media directories exist on pve-personal

### Phase 1: Database
- [ ] Create database and user on postgres.grid.local
- [ ] Apply schema
- [ ] Test connectivity from both hosts

### Phase 2: Orchestrator
- [ ] Run Terraform to create LXC
- [ ] Run Ansible to provision
- [ ] Verify dashboard at http://transcription-orchestrator.grid.local:8080
- [ ] Check logs: `journalctl -u transcription-orchestrator -f`

### Phase 3: Worker
- [ ] Verify Docker Desktop + GPU on gaming-pc
- [ ] Deploy docker-compose stack
- [ ] Verify health: `curl http://gaming-pc.grid.local:9000/health`
- [ ] Test GPU: check Speaches/Pyannote logs for CUDA

### Phase 4: Integration
- [ ] Add Prometheus scrape targets
- [ ] Verify logs in Grafana/Loki
- [ ] Create/import dashboard

### Phase 5: End-to-End Test
- [ ] Drop a test audio file in watch directory
- [ ] Monitor orchestrator dashboard
- [ ] Verify transcription output
- [ ] Check database for job records

---

## Rollback Plan

### Orchestrator
```bash
# Stop service
systemctl stop transcription-orchestrator

# Or destroy LXC
terraform destroy -target=proxmox_virtual_environment_container.transcription_orchestrator
```

### Worker
```bash
# On gaming-pc WSL
cd /path/to/worker
docker compose down -v
```

### Database
```sql
DROP DATABASE transcription;
DROP USER transcription;
```

---

## Future Improvements

1. **Container Registry**: Build and push orchestrator image to docker-registry.grid.local
2. **Ansible for Windows**: Investigate Ansible + WinRM for gaming-pc automation
3. **High Availability**: Multiple workers with load balancing
4. **S3 Storage**: Store transcriptions in MinIO instead of filesystem
