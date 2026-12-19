# How Echo is deployed

Last checked: 2026-12-18. This document describes what runs on the grid today, how a push to `main` becomes a running service, and how to operate, roll back and
rebuild it. It replaces the Ansible-based instructions in `deploy/README.md`, which describe an older design (a systemd service, the host name `gaming-pc`, and
Speaches on port 9000). The design of the code itself is in `architecture.md` and `worker-architecture.md`. The GPU watcher has its own document,
`gpu-watch.md`.

## 1. In one page

Names: `gaming-pc`, used in older documents, is the old name of windows-pc (10.0.0.50). `gaming.grid.local` still points at it.

- A push to `main` on Forgejo tests the code, builds the images that changed, and deploys them. Nobody types a deploy command.
- Two things are deployed: the broker (an OCI container on Proxmox) and the worker stack (three containers in Docker inside WSL on windows-pc).
- Forgejo is the main remote. A push mirror copies every push to GitHub.
- A manual run of the same workflow redeploys, or rolls one part back to an earlier image, with no code change.
- The client (the program that watches a folder and uploads recordings) is not deployed by CI. See section 11.

| Part                  | Where it runs                                 | Address                          | Deployed by                                              |
| --------------------- | --------------------------------------------- | -------------------------------- | -------------------------------------------------------- |
| Broker                | Container 119 on pve-personal                 | `echo.grid.local`, 10.0.0.66:8080 | CI job `deploy-broker` (Terraform and Ansible)           |
| PostgreSQL            | Container on pve-personal                     | `postgres.grid.local`, 10.0.0.100 | Not part of this repository                              |
| Worker                | Docker in WSL on windows-pc                   | metrics on 10.0.0.50:9091        | CI job `deploy-worker` (Docker Compose)                  |
| Speaches              | Docker in WSL on windows-pc, with the GPU     | Docker network only              | The same job, the same compose file                      |
| GPU watch             | Docker in WSL on windows-pc                   | none                             | The same job (see `gpu-watch.md`)                        |
| Forgejo runner (VM)   | A VM on the grid, label `host`                | not used by clients              | Ansible, from the `grid-machines` repository             |
| Forgejo runner (WSL)  | Inside WSL on windows-pc, label `windows-gpu` | not used by clients              | Ansible, from the `grid-machines` repository             |

## 2. The picture

```
 portus (you) -- git push --> Forgejo  git.grid.local:3000  (thassiov/echo, branch main)
                                 |  \__ push mirror (deploy key) --> GitHub thassiov/transcription-system
                                 |
                                 v  workflow .forgejo/workflows/deploy.yml
        +------------------------+--------------------------------------------+
        | runner VM, label "host"                     | runner in WSL, label "windows-gpu"
        |  changes -> test -> build images            |  deploy-worker
        |  push images to docker-registry.grid.local:5000                       |
        |  deploy-broker (Terraform + Ansible)        |  docker compose up -d
        v                                             v
   broker, CT 119 on pve-personal               windows-pc (10.0.0.50), WSL Ubuntu, Docker engine in Ubuntu
   echo.grid.local:8080                           echo-worker  <-- jobs --  PostgreSQL (PGQueuer)
        |   ^                                     speaches (Whisper + diarization, GPU, GTX 1650)
        |   |                                     gpu-watch (checks the GPU, restarts Speaches if it is lost)
        |   +-- worker uploads results            fastembed (not Echo: embeddings for engram)
        v
   audio and results on pve-personal storage
```

A client uploads audio to the broker. The broker stores the file, puts a job in PostgreSQL, and reports progress. The worker takes the job, downloads the
audio from the
broker, sends it to Speaches, merges the transcript with the speaker labels, and uploads the results (JSON, SRT, TXT) back to the broker.

## 3. From a push to a running service

The workflow is `.forgejo/workflows/deploy.yml`, named "echo ci". It runs on every push to `main` and on a manual run (`workflow_dispatch`).

### 3.1 Jobs

| Job              | Runs on       | What it does                                                                                       |
| ---------------- | ------------- | -------------------------------------------------------------------------------------------------- |
| `changes`        | `host`        | Works out which parts changed and which image tags to use                                          |
| `test`           | `host`        | Tests for the GPU watch script, then the Python unit tests on Python 3.11 in a container           |
| `build-broker`   | `host`        | Builds `echo/broker:<tag>` and pushes it to the registry                                           |
| `build-worker`   | `host`        | Builds `echo/worker:<tag>` and pushes it to the registry                                           |
| `deploy-broker`  | `host`        | Terraform and Ansible, then waits for the broker's `/health`                                       |
| `deploy-worker`  | `windows-gpu` | Copies the stack files, pulls the image, runs `docker compose up -d`, then checks health           |

`concurrency: echo-deploy` makes two runs queue instead of overlapping, and a running deploy is never cancelled.

### 3.2 What counts as a change

On a push, `changes` compares the pushed commits with the previous head (`git diff --name-only <before> HEAD`). If the previous head is unknown it treats
every file
as changed. The rules, as regular expressions on the changed paths:

- Broker: `broker/`, `shared/`, `deploy/docker/Dockerfile.broker`, `deploy/pipeline/`, `pyproject.toml`.
- Worker: `worker/`, `shared/`, `deploy/docker/Dockerfile.worker`, `deploy/docker/docker-compose*`, `deploy/docker/gpu-watch*`, `deploy/docker/tests/`,
  `pyproject.toml`.

A change to `client/`, `docs/` or `grafana/` alone deploys nothing. A change to `shared/` or `pyproject.toml` deploys both parts.

### 3.3 Image tags

Images are tagged with the first 8 characters of the commit (for example `echo/worker:50983adb`). Use these tags and never `latest`: the `latest` tag in the
registry was damaged
once and is not reliable. The registry is `docker-registry.grid.local:5000`, served over HTTPS with a private certificate authority ("grid ci root"); every
machine that pulls
from it must trust that CA (the runners, the PVE hosts and the Docker engine on windows-pc already do).

### 3.4 Rolling back, redeploying, forcing a deploy

Run the workflow by hand in Forgejo (repository, Actions, "echo ci", Run workflow), or with `grid deploy echo`, which starts the same workflow.

| Input given                | What happens                                                                                          |
| -------------------------- | ----------------------------------------------------------------------------------------------------- |
| none                       | Builds and deploys both parts at the head of `main` (a forced redeploy)                               |
| `version=<tag>`            | Deploys the existing broker image with that tag. The tests and builds are skipped                     |
| `worker_version=<tag>`     | Deploys the existing worker image with that tag. The tests and builds are skipped                     |

`changes` checks that the tag exists in the registry before it goes on. List the tags that exist with
`curl --cacert ~/.config/ci-ca/ca.crt https://docker-registry.grid.local:5000/v2/echo/worker/tags/list`.

Rolling back the worker also rolls back the `gpu-watch` container, because it uses the worker image, but it keeps using the compose file already on windows-pc
(a rollback
does not check out old files; the compose and script copied to the machine come from the checkout of the run, which is the head of `main`).

## 4. The broker

### 4.1 What it is

A FastAPI program that stores uploads and results on disk, keeps job metadata in PostgreSQL, and queues jobs with PGQueuer. API reference: `broker-api.md`.
The container
image is built from `deploy/docker/Dockerfile.broker` (the package is installed editable in `/app`) and runs as the user `echo` (uid 999).

### 4.2 The service definition

`deploy/pipeline/service.yml` is the only description of the broker's container. Terraform and Ansible both read it.

| Field                   | Value                                  | Meaning                                                                                |
| ----------------------- | -------------------------------------- | -------------------------------------------------------------------------------------- |
| `ctid`, `pve_host`      | 119, pve-personal                      | The container id and the Proxmox host                                                   |
| `ip`, `mac`             | 10.0.0.66, `BC:24:11:00:00:66`         | Fixed. OPNsense hands out the address by MAC                                            |
| `dns_aliases`           | `broker.echo.grid.local`               | The worker's default configuration uses this name                                       |
| `cores`, `memory_mb`    | 1, 512                                 | See the limitation on large uploads in section 10                                       |
| `disk_gb`, `datastore`  | 4, `storage-ssd-sdb4`                  | The root disk only. Audio is on a bind mount, below                                     |
| `env`                   | `ECHO_STORAGE_DIR=/data/storage`, `ECHO_STORAGE_QUOTA_GB=100` | The storage folder and its quota                                        |

Two bind mounts, both on pve-personal under `/mnt/pve/storage-ssd-sdb4/srv/echo/`:

| Host folder | In the container | Owner on the host                | Holds                                                         |
| ----------- | ---------------- | -------------------------------- | ------------------------------------------------------------- |
| `storage`   | `/data/storage`  | `100999:100999` (container uid 999) | Uploaded audio and extracted files. Survives every deploy |
| `secrets`   | `/secrets`       | `100000:100999`, mode 0750       | The database URL, as the file `echo_database_url`             |

The offset of 100000 is Proxmox's user mapping for unprivileged containers: container uid 0 is host uid 100000, and uid 999 is 100999.

### 4.3 What the deploy does

1. Clones the shared library `grid-deploy-lib` at the tag in `LIB_REF` (v3 in this workflow) into `deploy/pipeline/.lib`. The library holds the Terraform module
   (`oci-container`) and the Ansible playbooks (`prepare.yml`, `configure.yml`).
2. `prepare.yml` makes the bind-mount folders with the right owners.
3. Terraform (`deploy/pipeline/terraform/main.tf`) creates or updates the container with the `bpg/proxmox` provider (pinned to 0.97.1). The state is in
   PostgreSQL, in the
   `tfstate` database, schema `echo` (`PG_CONN_STR`). The provider replaces the container when the image tag changes; the data survives because it is on the
   bind mounts.
4. `configure.yml` sets the container up and adds the DNS records (`echo.grid.local` and the alias) and a static DHCP lease for the MAC in OPNsense.
5. The job polls `http://10.0.0.66:8080/health` for up to a minute.

### 4.4 Configuration inside the container

`broker/config.py` reads settings from environment variables with the prefix `ECHO_`, and from files in `/secrets` named after the setting. The database URL
is the file
`/secrets/echo_database_url`. An environment variable wins over a file. The file is written by hand, not by CI (section 6).

## 5. The worker stack on windows-pc

### 5.1 The machine

windows-pc is a Windows 11 laptop with an NVIDIA GTX 1650 (4 GB) and an AMD integrated GPU, address 10.0.0.50. Everything for Echo runs inside WSL 2, in the
distribution
`Ubuntu`, on the Docker engine installed in Ubuntu. There is no Docker Desktop (removed on 2026-12-14; it took over the Docker socket when anyone logged in).

- WSL starts at boot with nobody logged in, through the scheduled task `grid-wsl-keepalive`. The Echo stack comes back by itself after a reboot (tested on
  2026-12-14).
- The engine listens on `/var/run/docker.sock` and also on `/run/docker-native.sock`. Use the second if the first is ever not the Ubuntu engine.
- Windows forwards ports into WSL with `netsh interface portproxy`. The keep-alive task rewrites the forward targets after each WSL start. Echo needs no
  inbound port;
  the worker only connects out. The metrics port 9091 is published inside WSL only.
- Full details and the history of the problems on this machine: the runbook in the workbench (`infra/2026-12-12/docs/*-07-gotchas-and-runbook.md`, section 2).

### 5.2 The runner

The job `deploy-worker` runs on a Forgejo runner that lives inside WSL on windows-pc, with the label `windows-gpu`. It is the only way CI reaches that Docker
engine without
SSH into Windows (which needs a login). It makes only outbound connections. Its service is `forgejo-runner` (systemd, inside WSL), and its home is
`/var/lib/forgejo-runner`,
owned by the user `runner`. It is installed and kept by Ansible from the `grid-machines` repository (`wsl-worker.yml`).

### 5.3 The stack folder

`/var/lib/forgejo-runner/echo` on windows-pc (inside WSL), owned by `runner`:

| File                          | Written by                | Content                                                                            |
| ----------------------------- | ------------------------- | ---------------------------------------------------------------------------------- |
| `docker-compose.worker.yml`   | `deploy-worker`           | The three services (worker, Speaches, GPU watch). From `deploy/docker/`            |
| `docker-compose.windows-pc.yml` | `deploy-worker`         | Parts for this machine only: the project name `echo-prod`, the external volume    |
| `gpu-watch.sh`                | `deploy-worker`           | The GPU watcher script, mounted into its container                                 |
| `patches/`                    | `deploy-worker`           | Shell patches that Speaches applies when it starts (from `worker/patches/`)        |
| `worker.env`                  | By hand, mode 600         | `ECHO_DB_PASSWORD`, the worker's database password. The deploy fails if it is missing |

The checkout of a CI run is temporary, so the deploy copies the files here and the containers mount them from here.

### 5.4 The containers

The compose project is `echo-prod`. The files are `deploy/docker/docker-compose.worker.yml` and `deploy/docker/docker-compose.windows-pc.yml`.

| Container      | Image                                              | Purpose                                                                                           |
| -------------- | -------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `echo-worker`  | `docker-registry.grid.local:5000/echo/worker:<tag>` | PGQueuer consumer. Takes jobs from PostgreSQL, calls Speaches, uploads results to the broker      |
| `speaches`     | `ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1` | Whisper (`Systran/faster-whisper-small`, float16, CUDA) and speaker diarization               |
| `gpu-watch`    | the worker image                                   | Checks the GPU and restarts Speaches when it is lost. See `gpu-watch.md`                          |

Worker settings (environment in the compose file): `ECHO_WORKER_DATABASE_URL` (PostgreSQL at 10.0.0.100, user `echo`, password from `worker.env`),
`ECHO_WORKER_BROKER_URL=http://10.0.0.66:8080`, `ECHO_WORKER_SPEACHES_URL=http://speaches:8000`. The worker waits for Speaches to be healthy before it starts.

Speaches is not published on the LAN, on purpose. Only the worker can reach it, over the compose network.

Speaches starts through `worker/patches/speaches-startup.sh`. It applies the patches (download status, streaming events, diarization progress), starts the
server, downloads
the models through its own API, and creates `/tmp/speaches-ready` when it is done. Its health check needs three things:

1. `/tmp/speaches-ready` exists,
2. `curl http://localhost:8000/health` answers,
3. `nvidia-smi -L` works inside the container, so a lost GPU shows as `unhealthy`.

The health check has a start period of 15 minutes, for model downloads on a slow connection.

The model cache is the Docker volume `speaches-hf-cache` (declared external in the windows-pc file, so it is not tied to the project name). It holds the
Whisper small
model, the Wespeaker speaker embedding model and the segmentation model. Never run `docker compose down -v` there; the models would download again.

### 5.5 What the deploy job does

1. Checks out the repository.
2. Guard step: stops with a message if `docker info` says "Docker Desktop". The worker belongs to the Ubuntu engine, and a deploy into Desktop's engine would
   start a second copy in the wrong place.
3. Copies the compose files, `gpu-watch.sh` and `patches/` into the stack folder, and checks that `worker.env` exists.
4. `docker pull` of the worker image with the tag, then `docker compose -f docker-compose.worker.yml -f docker-compose.windows-pc.yml --env-file worker.env up
   -d`.
5. Waits up to 3 minutes for `echo-worker` to be healthy and to run the image with the expected tag.
6. Waits for `gpu-watch` to log "gpu-watch started" and checks that the line reached Loki. A missing Loki line is a warning, not a failure.

Compose recreates only the services whose definition changed. Speaches is not recreated unless its definition changes, so a worker deploy does not restart it.

## 6. Secrets

None of these is in the repository.

| Secret                                   | Where it lives                                                  | Used by                                                  |
| ---------------------------------------- | --------------------------------------------------------------- | -------------------------------------------------------- |
| Broker database password                 | 1Password item `postgres-echo`; written into `/secrets/echo_database_url` on pve-personal by `deploy/pipeline/ansible/secrets.yml`, run by hand | The broker |
| Worker database password                 | `worker.env` on windows-pc, by hand                             | The worker                                               |
| Hugging Face token                       | 1Password item `huggingface-echo`                               | Only if a model download needs it (the models in use are public) |
| Proxmox, OPNsense, Terraform state, SSH keys | Forgejo repository secrets: `PVE_PASSWORD`, `PG_CONN_STR`, `OPNSENSE_API_KEY`, `OPNSENSE_API_SECRET`, `HOMELAB_SSH_KEY`, `MARSHAL_SSH_KEY` | `deploy-broker` |
| GitHub deploy key                        | The push mirror's own setting in Forgejo                        | The mirror to GitHub                                     |

To change the database password of the `echo` role (done on 2026-12-19; use the same steps again if it ever leaks):

1. Store the new value in 1Password (`postgres-echo`) first, so it cannot be lost.
2. Run `ALTER ROLE echo WITH PASSWORD '...'` in Postgres (CT 109, through `pct exec`, with the statement on standard input so the password is not in a process list).
3. Run the secrets playbook (the command is in the header of `deploy/pipeline/ansible/secrets.yml`), then restart the broker: `sudo pct reboot 119` on pve-personal.
4. On windows-pc, write the new value into `worker.env` (as the user `runner`, mode 600), then recreate the worker from the stack folder:
   `sudo -u runner sh -c "cd /var/lib/forgejo-runner/echo && ECHO_WORKER_TAG=<tag> docker compose -f docker-compose.worker.yml -f docker-compose.windows-pc.yml --env-file worker.env up -d --force-recreate --no-deps echo-worker"`.
5. Check that the old value is rejected, and send a short recording through the client. Delete any backup of the old `worker.env`.

Do steps 2 to 4 close together: between step 2 and the restarts, new connections from the old broker and worker fail (existing ones keep working).

## 7. Forgejo and GitHub

- Main remote: `git@git.grid.local:thassiov/echo.git` (`origin`). Default branch `main`.
- GitHub: `thassiov/transcription-system`, a push mirror that Forgejo keeps up to date after each push (remote `github` locally, same commits). Check it in
  Forgejo, repository
  settings, mirrors: the last update time and the last error.
- The branches `gaming-pc-wip` and `portus-wip` hold old work in progress and are not deployed.

## 8. Operating it

### 8.1 Is it up?

```bash
curl -s http://echo.grid.local:8080/health          # status, database, storage used
curl -s http://echo.grid.local:8080/api/status      # queue counts, worker reachability
curl -s http://echo.grid.local:8080/jobs/<id>       # one job, with status and result summary
```

On windows-pc (from portus; the shell there is `cmd.exe`, so wrap WSL commands in base64 as the runbook shows):

```bash
docker ps                                           # echo-worker, speaches, gpu-watch, fastembed: all "healthy"
docker exec speaches nvidia-smi -L                  # the GPU must be listed
docker logs --tail 20 echo-worker
docker logs --tail 20 gpu-watch
```

Metrics: the worker on `10.0.0.50:9091/metrics`, the broker on `10.0.0.66:8080/metrics`. Logs of the GPU watch are in Loki (`{job="gpu-watch"}`).

### 8.2 Sending a recording by hand

```bash
curl -F "file=@recording.mkv" http://echo.grid.local:8080/upload     # returns job_id and file_id
curl -s http://echo.grid.local:8080/jobs/<job_id>                    # status: queued, picked, successful, failed
curl -s "http://echo.grid.local:8080/files/<file_id>/result"         # transcript with speaker labels (JSON)
curl -s "http://echo.grid.local:8080/files/<file_id>/result?format=srt"   # or txt
```

A 40 second clip takes about 8 to 11 seconds on the GTX 1650. A job in status `picked` with the progress stuck at "Transcribing 0%" usually means the GPU is
lost (see `gpu-watch.md`).

### 8.3 Redeploying and rolling back

See section 3.4. To restart the worker stack by hand: `docker compose -f docker-compose.worker.yml -f docker-compose.windows-pc.yml --env-file worker.env up
-d` in
`/var/lib/forgejo-runner/echo`, as the user `runner` (`sudo -u runner`). Never use `docker start` for Speaches (its startup depends on compose), and never
`down -v`.

### 8.3a After a power cut on pve-personal

On 2026-12-18 pve-personal lost power (the journal ends at 13:50:45 and the host booted at 13:52:33). Postgres (CT 109) was recovering when the broker (CT 119) started. The broker tried to
connect once, failed, and exited. An OCI container has no restart policy, so the container stopped and stayed stopped for 23 hours until someone noticed. Authelia (CT 113) stopped the same way.

Since commit of 2026-12-19 the broker waits for the database at startup, with backoff (1, 2, 4, 8 then 10 seconds), for up to `ECHO_DATABASE_CONNECT_WAIT_SECONDS` (300). It logs "Database not ready,
waiting" for each attempt. A wrong password still fails at once. If the broker is stopped after a power cut anyway, start it: `ssh marshal@10.0.0.12 "sudo pct start 119"`, then check `/health`.

Other OCI containers that need a database and have no retry can stop the same way. The shared deploy library has no start order yet (planned for `grid-deploy-lib` v9: a `startup` order so that
Postgres and Valkey start first).

### 8.4 After a reboot of windows-pc

Nothing to do. WSL starts at boot, the engine starts, and all containers restart through their restart policy. Allow about two minutes. If a deploy fails
afterwards with the message
about Docker Desktop, someone reinstalled Docker Desktop; see the runbook.

## 9. Rebuilding from nothing

To recreate Echo on a clean grid, in this order:

1. PostgreSQL: the `echo` database and role exist, the schema in `docs/schema.sql` is applied, and PGQueuer is installed (`pgq upgrade`). The password is in
   1Password (`postgres-echo`).
2. Forgejo: the repository `thassiov/echo` with the repository secrets in section 6, the runner VM (label `host`) and the WSL runner (label `windows-gpu`),
   both registered.
3. The registry, with the CA trusted on every machine that pulls from it.
4. On pve-personal: run `prepare.yml` (the first broker deploy does it), then run `secrets.yml` by hand to write the database URL.
5. On windows-pc: WSL with systemd, the Docker engine with the NVIDIA runtime, the keep-alive task, the folder `/var/lib/forgejo-runner/echo` with
   `worker.env`, and the volume `speaches-hf-cache`.
6. Push to `main`, or run the workflow by hand. The first run builds both images and deploys both parts.
7. DNS: `echo.grid.local` and `broker.echo.grid.local` point at 10.0.0.66 (the broker deploy sets this in OPNsense).

The machines are set up by the Ansible in the `grid-machines` repository. The Terraform module and playbooks the broker deploy uses are in the `grid-deploy-
lib` repository.

## 10. Known limits and problems

- The broker reads a whole upload into memory, and the container has 512 MB. A very large recording can fail. The fix (streaming the upload to disk) is
  planned and not done.
- The broker records `processing_time_seconds: 0.0` and `started_at: null` for finished jobs. The numbers are wrong; the transcripts are not affected. The
  worker's log has the real time.
- `DELETE /jobs/<id>` returned 404 for a job that exists when tried on 2026-12-14. Not investigated.
- Speaches can hang while loading the Whisper model (2026-12-18): the job stays in `picked` with no CPU, GPU or network activity until Speaches is restarted.
  `gpu-watch` detects a hang of the model load (see `gpu-watch.md`, section 2.0) and restarts Speaches. See `client-install.md`, section 7.
- The GPU is sometimes lost inside the running Speaches container (2026-12-14 and 2026-12-17). The cause is not known. `gpu-watch` records it and restarts
  Speaches. See `gpu-watch.md`.
- The worker needs the PostgreSQL address and password in two places (compose file and `worker.env`), and a change of address needs a redeploy.
- A single runner in WSL runs one job at a time. A long worker deploy delays other jobs for windows-pc (the fastembed service for engram will use the same
  runner).
- PGQueuer is not pinned to a fixed version in `pyproject.toml`.
- Disk space on the machines that hold Echo's data is tight in places (pve-personal's NAS disk was at 96% on 2026-12-14). The quota of the broker is 100 GB.

## 11. Not covered by CI yet

- The client (`client/`): the watch-folder program that uploads recordings. No pipeline builds or installs it. It is installed on a workstation with
  `deploy/client/install.sh`, as a systemd user service (portus, 2026-12-17, watching `~/Desktop/echo-inbox`). See `client-install.md`. Updating it means
  running
  the script again.
- The Grafana dashboards in `grafana/`: imported by hand.
- Alerts: there is no alert for a stuck job or a lost GPU yet. The GPU watch logs to Loki and restarts Speaches, but nothing sends a message. This waits for a
  Discord or Slack webhook.

## 12. Related

- `gpu-watch.md`: the GPU watcher, in detail.
- `client-install.md`: installing and running the client on a workstation, and what the first real run showed.
- `architecture.md`, `architecture-pgqueuer.md`, `worker-architecture.md`, `broker-api.md`: how the code works.
- `observability.md`: metrics and logs.
- Runbook for windows-pc and the grid (symptom, cause, check and fix): workbench `infra/2026-12-12/docs/*-07-gotchas-and-runbook.md`.
- `.forgejo/workflows/deploy.yml`, `deploy/pipeline/`, `deploy/docker/`: the code this document describes.
