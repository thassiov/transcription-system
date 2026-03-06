# Echo Deployment

Production deployment for Echo distributed transcription system on grid.local.

**Automation is managed via Terraform and Ansible in the grid.local repository.**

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
    |   (10.0.0.66)     |         |   (10.0.0.105)    |
    |   LXC on pve-     |         |   Windows/WSL     |
    |   personal        |         |   with GPU        |
    +-------------------+         +---------+---------+
                                            |
                                  +---------v---------+
                                  |    Speaches       |
                                  |  (Whisper Server) |
                                  |   localhost:9000  |
                                  +-------------------+
```

## Components

| Component | Host | Port | Description |
|-----------|------|------|-------------|
| Broker | echo.grid.local (10.0.0.66) | 8080 | FastAPI + PGQueuer job management |
| Worker | gaming-pc (10.0.0.105) | - | PGQueuer consumer, transcription |
| Speaches | gaming-pc:9000 | 9000 | Whisper transcription server |
| PostgreSQL | postgres.grid.local (10.0.0.100) | 5432 | Job queue + metadata storage |

## Prerequisites

1. **PostgreSQL** - `echo` database with credentials in 1Password ("PostgreSQL - echo")
2. **Speaches** - Running on gaming-pc at port 9000
3. **LXC Container** - ID 119 on pve-personal (Debian 12)
4. **SSH Keys** - `~/.ssh/marshal` for automation access
5. **Ansible Vault** - `vault_echo_db_password` set in grid.local vault

## Deployment (via Ansible)

All deployment is managed through the grid.local repository.

### Full Deployment
```bash
cd /storage/dev/personal/grid.local/ansible
./run-ansible.sh ansible-playbook playbooks/echo.yml
```

### Individual Components
```bash
cd /storage/dev/personal/grid.local/ansible

# Database schema only
./run-ansible.sh ansible-playbook playbooks/echo-database.yml

# Broker only (to LXC)
./run-ansible.sh ansible-playbook playbooks/echo-broker.yml

# Worker only (to gaming-pc WSL)
./run-ansible.sh ansible-playbook playbooks/echo-worker.yml
```

## Infrastructure (via Terraform)

The LXC container is defined in Terraform:

```bash
cd /storage/dev/personal/grid.local/terraform

# Plan changes
terraform plan

# Apply (creates/updates LXC)
terraform apply
```

Key resource: `proxmox_virtual_environment_container.echo` (CT 119)

## Ansible Roles

| Role | Location | Description |
|------|----------|-------------|
| echo-database | `roles/echo-database/` | Creates database, user, applies schema |
| echo-broker | `roles/echo-broker/` | Deploys FastAPI broker to LXC |
| echo-worker | `roles/echo-worker/` | Deploys worker to gaming-pc WSL |

## Configuration

### Environment Variables

**Broker** (`/opt/echo/.env`):
```bash
ECHO_DATABASE_URL=postgresql://echo:<password>@postgres.grid.local:5432/echo
ECHO_STORAGE_DIR=/opt/echo/storage
ECHO_HOST=0.0.0.0
ECHO_PORT=8080
```

**Worker** (`/opt/echo/.env` in WSL):
```bash
ECHO_WORKER_DATABASE_URL=postgresql://echo:<password>@postgres.grid.local:5432/echo
ECHO_WORKER_BROKER_URL=http://echo.grid.local:8080
ECHO_WORKER_SPEACHES_URL=http://localhost:9000
```

## Secrets

Database password is stored in 1Password:
```bash
python3 /storage/dev/personal/grid.local/tools/secrets/secrets.py get "PostgreSQL - echo" password
```

The password is loaded into Ansible via vault variables.

## DNS

The broker uses the DNS entry for `echo.grid.local` (10.0.0.66).

## Systemd Services

**Broker** (on echo LXC):
- Service: `echo-broker.service`
- User: `echo`
- WorkingDir: `/opt/echo`
- Logs: `/var/log/echo/broker.log`

**Worker** (on gaming-pc WSL):
- Service: `echo-worker.service` (WSL systemd)
- User: `marshal`
- WorkingDir: `/opt/echo`
- Logs: `/var/log/echo/worker.log`

## Manual Operations

### Check Service Status
```bash
# Broker
ssh -i ~/.ssh/marshal marshal@echo.grid.local "systemctl status echo-broker"

# Worker (via WSL)
ssh -i ~/.ssh/id_rsa 'thassio victor'@gaming-pc.grid.local "wsl -d Ubuntu -e systemctl status echo-worker"
```

### View Logs
```bash
# Broker
ssh -i ~/.ssh/marshal marshal@echo.grid.local "tail -f /var/log/echo/broker.log"

# Worker
ssh -i ~/.ssh/id_rsa 'thassio victor'@gaming-pc.grid.local "wsl -d Ubuntu -e tail -f /var/log/echo/worker.log"
```

### Restart Services
```bash
# Broker
ssh -i ~/.ssh/marshal marshal@echo.grid.local "sudo systemctl restart echo-broker"

# Worker
ssh -i ~/.ssh/id_rsa 'thassio victor'@gaming-pc.grid.local "wsl -d Ubuntu -e sudo systemctl restart echo-worker"
```
