# Echo deployment

Echo is deployed by Forgejo Actions: a push to `main` tests the code, builds the images that changed, and deploys them. Nobody runs deploy commands by hand.
The full description (how it works, how to operate it, how to roll back, how to rebuild it) is in [docs/deployment.md](../docs/deployment.md).
The GPU watcher has its own document: [docs/gpu-watch.md](../docs/gpu-watch.md).

This file used to describe an older design (an Ansible deploy from the grid.local repository, systemd services, the host name `gaming-pc`, and Speaches on
port 9000).
None of that is how Echo runs now. The old text is in the git history.

## What is in this folder

| Path                                      | What it is                                                                                                       |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `pipeline/service.yml`                    | The broker's container: id, address, size, mounts, image. Terraform and Ansible both read it                     |
| `pipeline/terraform/`                     | Terraform for the broker's container (the module comes from the `grid-deploy-lib` repository)                    |
| `pipeline/ansible/inventory.yml`          | The Proxmox host the Ansible steps talk to                                                                       |
| `pipeline/ansible/secrets.yml`            | Run by hand. Writes the broker's database URL into the secrets folder on pve-personal                            |
| `docker/Dockerfile.broker`                | The broker image                                                                                                 |
| `docker/Dockerfile.worker`                | The worker image (also used by the GPU watch container)                                                          |
| `docker/docker-compose.worker.yml`        | The worker stack on windows-pc: `echo-worker`, `speaches`, `gpu-watch`                                           |
| `docker/docker-compose.windows-pc.yml`    | The parts that belong to windows-pc only (project name, the existing model cache volume)                         |
| `docker/gpu-watch.sh`                     | The GPU watcher script                                                                                           |
| `docker/tests/test_gpu_watch.sh`          | Tests for the watcher script. They run in CI                                                                     |
| `docker/dev/`                             | Compose files for development and testing from portus. Not used in production                                    |
| `client/install.sh`                       | Installs the client on a workstation as a systemd user service that watches a folder. See `docs/client-install.md` |
| `client/echo-client.service.in`           | The service file template the installer fills in                                                                 |

The workflow is `.forgejo/workflows/deploy.yml`.

## The short version

| I want to                          | Do this                                                                                                          |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Deploy a change                    | Push to `main`                                                                                                   |
| Redeploy without a change          | Run the workflow "echo ci" by hand with no inputs (Forgejo, Actions), or `grid deploy echo`                      |
| Roll the broker back               | Run the workflow with `version=<8-character commit tag>`                                                         |
| Roll the worker back               | Run the workflow with `worker_version=<8-character commit tag>`                                                  |
| See whether it is up               | `curl http://echo.grid.local:8080/health`, and `docker ps` on windows-pc (section 8.1 of the deployment document) |
| Install the client on a workstation | `deploy/client/install.sh` (watches `~/Desktop/echo-inbox` by default)                                          |
| Read what the GPU was doing        | Grafana, Loki, `{job="gpu-watch"}`                                                                               |
| Change the broker's database URL   | Run `pipeline/ansible/secrets.yml` by hand (the command is in its header), then redeploy the broker             |
| Change the worker's password       | Edit `worker.env` in `/var/lib/forgejo-runner/echo` on windows-pc, then redeploy the worker                     |

## Names you may meet

`gaming-pc` is the old name of windows-pc (10.0.0.50, `gaming.grid.local` still points at it). Older documents in `docs/` use the old name.
