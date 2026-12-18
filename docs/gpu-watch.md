# GPU watch

Last checked: 2026-12-18. The GPU watch is a small container in the worker stack on windows-pc. It checks that the GPU still works inside the Speaches
container, records what the
machine was doing when it stops working, and restarts Speaches when the GPU is lost. This document says why it exists, what it does, how to read what it logs,
and how to
change it. How the stack is deployed is in `deployment.md`.

## 1. Why it exists

Speaches runs Whisper and the speaker diarization on the GPU (an NVIDIA GTX 1650 with 4 GB, in a laptop that also has an AMD integrated GPU). On two occasions
the GPU became
unreachable inside the long-running Speaches container:

| When                          | What was seen                                                                                             |
| ----------------------------- | --------------------------------------------------------------------------------------------------------- |
| 2026-12-14, around 10:59      | Right after a Windows login. Docker Desktop had also started at that login (it has since been removed)    |
| 2026-12-17, about 04:45       | In the night, with nobody logged in. The time is computed from the number of failed health checks        |

The symptoms were the same both times:

- `nvidia-smi -L` inside Speaches printed `Failed to initialize NVML: GPU access blocked by the operating system`.
- Speaches `/health` still answered `200`, so a health check that only asked `/health` said "healthy".
- A job was taken by the worker, showed "Transcribing 0%" and never moved. The GPU showed 0% use.
- The host (WSL) and a brand-new container saw the GPU normally. Only the container that had been running for days had lost it, so it holds a stale handle.
- Restarting the Speaches container fixed it every time.

Windows logged nothing that explains it: no display driver reset (no `nvlddmkm` or `Display` events), no sleep or resume, and no driver update in the three
days checked.
Steam and the Epic launcher were running, but the last game overlay log was 15 hours before the second loss. Games and CUDA containers share the GPU by time-
slicing, so a game
does not take the GPU away; only a driver reset or running out of video memory could, and neither was logged.

The best guess, not proven, is that the laptop switches the NVIDIA GPU off when it is idle (at idle it sits in power state P8 at about 1 W) and on again
later, and a container
that held the GPU across the switch keeps a dead handle. The GPU watch exists to settle that: it records the power state and load before each loss, and it
keeps the stack
working in the meantime.

## 2. What it does

Every `INTERVAL` seconds (10 by default) it runs two probes:

| Probe    | What it runs                              | What a failure means                                                                                   |
| -------- | ----------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `local`  | `nvidia-smi -L` in the watcher's own container | The GPU is not reachable by a fresh process in a container that has been up a long time. This points at the whole machine, not only Speaches |
| `target` | `docker exec speaches nvidia-smi -L`      | The GPU is not usable inside Speaches                                                                  |

The target probe is skipped, and the state is reported as `starting`, while Speaches has been up for less than `MIN_UPTIME` seconds (120), because a starting
container may not be
ready. If Speaches is not running at all the state is `down`, and the watcher does nothing (someone may have stopped it on purpose).

The state is the pair of results, for example `local=ok target=fail`. The watcher then does three things:

1. It writes a line whenever the state changes, with the load, memory, power, temperature and performance state of the GPU at that moment.
2. It writes a heartbeat line every `HEARTBEAT` seconds (300), so a quiet period shows the GPU's idle behaviour and a missing heartbeat shows that the watcher
   itself stopped.
3. When the target probe has failed `FAILS` times in a row (3, so about 30 seconds), it restarts Speaches with `docker restart speaches`.

### 2.0 The model load probe

The two probes above cannot see every fault. On 2026-12-18 Speaches hung while loading the Whisper model: its log stopped at `Loading model Systran/faster-
whisper-small`, nothing used the CPU, the
GPU or the network for more than ten minutes, and the job stayed in `picked`. `nvidia-smi` worked and so did a CUDA test, so both probes reported a healthy
GPU. The third probe looks for this fault.

Every `WORK_INTERVAL` seconds (600) the watcher asks Speaches to load the Whisper model, with `POST /api/ps/Systran/faster-whisper-small` through `docker exec
speaches curl`. This is the step that
hung. A working Speaches answers `201` in about two seconds (measured: 1.7 s). It answers `409` if the model is already loaded, which also counts as working.

- No answer within `WORK_TIMEOUT` seconds (60), or an error status, counts as a failure. The watcher waits `WORK_RETRY_DELAY` seconds (5) and tries once more.
  Two failures in a row mean a hang, and
  the watcher restarts Speaches through the same limits as in section 2.1 (the restarts count together).
- The probe is skipped, and logged as skipped with the reason, in three cases: the model is already loaded (a job is using it, or one did in the last five
  minutes); the GPU is busy (load of
  `BUSY_UTIL` percent or more, or `BUSY_MEM` MiB or more of video memory used), because loading the model needs about 0.6 GB and a job in its speaker
  identification stage already holds 3.8 of the 4 GB;
  and Speaches is not up yet (the target state is `starting` or `down`).
- After a successful probe the model stays loaded until Speaches unloads it, five minutes after its last use. The probe therefore wakes the GPU from its idle
  state for a moment every ten minutes.
  If you are testing the idea that the GPU is lost while it idles in power state P8, set `WORK_PROBE=0`, or a longer `WORK_INTERVAL`, so the probe does not
  change what you are studying.
- The worst case from a hang to the restart is `WORK_INTERVAL` plus about two minutes.

### 2.1 Limits on restarting

A broken GPU must not cause a restart loop that interrupts jobs forever.

- It does not restart twice within `COOLDOWN` seconds (600).
- It restarts at most `MAX_HEALS` times (3) in any `HEAL_WINDOW` seconds (3600). After that it logs an `error` line, "not restarting speaches", and leaves the
  container alone. That line
  is the sign that a person is needed. It repeats at most once per cooldown.

### 2.2 What it does not do

- It does not restart the worker. The worker keeps running, and its next job succeeds once Speaches is back (the worker only talks to Speaches over HTTP).
- It does not restart a job that was running when the GPU was lost. Such a job fails or stalls and has to be retried by hand.
- It does not send a message to anyone. Alerts wait for a Discord or Slack webhook (see section 8).
- It does not look at Windows. The Windows event log still has to be compared by hand (section 5).

## 3. Where it runs

The service is `gpu-watch` in `deploy/docker/docker-compose.worker.yml`; the script is `deploy/docker/gpu-watch.sh`.

| Setting              | Value                                                                                                                 |
| -------------------- | --------------------------------------------------------------------------------------------------------------------- |
| Image                | The worker image, with the same tag. It has bash and curl, and the NVIDIA runtime adds `nvidia-smi`                  |
| Command              | `/bin/bash /gpu-watch.sh` (the script is mounted read-only from the stack folder)                                     |
| User                 | `root`, because it needs the Docker socket                                                                            |
| GPU                  | Reserved with the capability `utility` only, which is enough for `nvidia-smi` and does not use video memory           |
| Mounts               | `./gpu-watch.sh`, `/var/run/docker.sock`, and the host's `/usr/bin/docker` (read-only). The image has no Docker client of its own |
| DNS                  | 10.0.0.1, so it can resolve `loki.grid.local`                                                                         |
| Restart policy       | `unless-stopped`                                                                                                      |
| Health check         | The file `/tmp/gpu-watch-alive` was touched in the last minute (the loop touches it on every pass)                    |

Mounting the Docker socket gives the container control of the engine. That is acceptable on this machine, which runs only the stack in `deployment.md` and is
reachable by nothing
outside the LAN, but it is the reason the watcher is a separate small script and not part of the worker.

### 3.1 Settings

All settings are environment variables with the production values as defaults. Change them in the `environment` list of the service.

| Variable       | Default                           | Meaning                                                                          |
| -------------- | --------------------------------- | -------------------------------------------------------------------------------- |
| `TARGET`       | `speaches`                        | The container to probe and restart                                               |
| `INTERVAL`     | `10`                              | Seconds between probes                                                           |
| `FAILS`        | `3`                               | Failed target probes in a row before a restart                                   |
| `COOLDOWN`     | `600`                             | Seconds that must pass between two restarts                                      |
| `MAX_HEALS`    | `3`                               | Restarts allowed in one `HEAL_WINDOW`                                            |
| `HEAL_WINDOW`  | `3600`                            | Seconds, the window for `MAX_HEALS`                                              |
| `HEARTBEAT`    | `300`                             | Seconds between heartbeat lines                                                  |
| `WORK_PROBE`   | `1`                               | `1` runs the model load probe, `0` turns it off                                  |
| `WORK_INTERVAL` | `600`                            | Seconds between model load probes                                                |
| `WORK_TIMEOUT` | `60`                              | Seconds to wait for the model to load                                            |
| `WORK_RETRY_DELAY` | `5`                           | Seconds before the second try after a failed probe                               |
| `WORK_MODEL`   | `Systran/faster-whisper-small`    | The model the probe loads                                                        |
| `BUSY_UTIL`    | `10`                              | GPU load in percent from which the probe is skipped                              |
| `BUSY_MEM`     | `1500`                            | Video memory in MiB from which the probe is skipped                              |
| `MIN_UPTIME`   | `120`                             | Seconds the target must have been up before it is probed                         |
| `LOKI_URL`     | empty (set in the compose file to `http://loki.grid.local:3100/loki/api/v1/push`) | Where log lines are also sent. Empty means stdout only |
| `HOST_LABEL`   | `windows-pc`                      | The `host` label on the Loki stream                                              |
| `LOOPS`        | `0`                               | Number of passes. 0 means forever; the tests use a small number                  |
| `ALIVE_FILE`   | `/tmp/gpu-watch-alive`            | The file the health check looks at                                               |

## 4. The log

Each line is `<time in UTC> level=<level> <message>`. The same text goes to the container log and to Loki.

| Message starts with        | Level   | When                                                                                          |
| -------------------------- | ------- | --------------------------------------------------------------------------------------------- |
| `gpu-watch started`        | info    | When the container starts, with the settings and the GPU numbers                              |
| `state <state> (was <previous>)` | info or warn | When the pair of results changes. `warn` if either probe failed                         |
| `heartbeat <state>`        | info    | Every 5 minutes, with the number of restarts in the window and the result of the last model load probe |
| `restarting speaches: GPU probe failed N times in a row` | warn | Just before a restart                                           |
| `model load probe ok: model load answered 201 in 2s` | info | The probe loaded the Whisper model (or found it loaded, 409)                             |
| `model load probe skipped: <reason>` | info | The model was loaded, or the GPU was busy (section 2.0)                                           |
| `model load probe failed: <reason>; trying once more` | warn | The first try failed                                                                |
| `model load probe failed twice: <reason>` | warn | Both tries failed. A restart follows, within the limits                                   |
| `restarted speaches`       | info    | After `docker restart` returned                                                               |
| `docker restart speaches failed` | error | When the restart command itself failed                                                   |
| `not restarting speaches: already restarted N times in the last 3600s` | error | When the limit in section 2.1 is reached              |

The GPU numbers at the end of most lines are `gpu_util,mem_used,mem_total,power,temp,pstate=<values>`, read from `nvidia-smi` in the watcher's container. For
example
`0%,34MiB,4096MiB,1.24W,47,P8` is an idle GPU: 0% load, 34 MiB of 4096 MiB used, 1.24 W, 47 degrees, performance state P8 (the lowest). If `nvidia-smi` cannot
be read, the field holds its
error text instead.

Example of the first lines after a deploy:

```
2026-12-18T02:20:00Z level=info gpu-watch started target=speaches interval=10s fails=3 cooldown=600s max_heals=3/3600s gpu_util,...,pstate=0%,34MiB,4096MiB,1.09W,47,P8
2026-12-18T02:20:00Z level=info state local=ok target=ok (was none) target_uptime=488s gpu_util,...,pstate=0%,34MiB,4096MiB,1.24W,47,P8
2026-12-18T02:20:00Z level=info heartbeat local=ok target=ok target_uptime=488s restarts_in_window=0 gpu_util,...,pstate=0%,34MiB,4096MiB,1.24W,47,P8
```

### 4.1 Where to read it

- In Grafana: Explore, the Loki data source, query `{job="gpu-watch"}`. Narrow it with `{job="gpu-watch", level="warn"}` or `{job="gpu-watch"} |=
  "restarting"`. The labels are `job`,
  `host` and `level`.
- On the machine: `docker logs --tail 50 gpu-watch` in WSL (add `--since 24h` for a day).
- From the shell, against Loki directly:
  `curl -G http://loki.grid.local:3100/loki/api/v1/query_range --data-urlencode 'query={job="gpu-watch"}' --data-urlencode "start=$(( $(date +%s) - 3600
  ))000000000" --data-urlencode limit=50`.

If Loki is down, the watcher keeps working and writes to the container log only. Lines sent while Loki was down are not sent again later.

## 5. Finding the cause with it

When the GPU is lost, do this in order:

1. Find the first `level=warn` line with `target=fail`, and note its time (UTC; windows-pc is three hours behind in local time).
2. Read `local=` on that line. `local=ok` means a fresh process still sees the GPU and only Speaches lost it (a stale handle). `local=fail` means the GPU went
   away from the whole
   container, which points at Windows or the driver.
3. Read the heartbeats before it. A GPU that had been at `P8`, about 1 W and 0% for a long time, then failed, supports the idea that the laptop switched the
   GPU off. A GPU that was
   busy at the time (high load or memory near 4096 MiB) points at a game or another program taking the GPU.
4. Compare the time with the Windows event log on windows-pc: logons (Security events 4624 and 4647), sleep and resume and power source changes (Kernel-Power,
   ids 42, 105 and 107),
   and anything from `nvlddmkm`, `Display` or `dxgkrnl`. The commands used on 2026-12-17 are in the runbook.
5. Check what you were doing: a game started or closed, the lid, a charger, a login. Write the cause in the runbook when you know it.

If the loss is always preceded by a long period in P8, the next step is to stop the laptop switching the GPU off, in the NVIDIA settings (power management
mode "prefer maximum
performance") and in the Windows power plan, and to check whether the problem disappears.

## 6. Tests

`deploy/docker/tests/test_gpu_watch.sh` runs the script with stand-ins for `nvidia-smi`, `docker` and `curl`, so it needs no GPU and no Docker. Each stand-in
reads its answer from a
file, so a test sets the scene, runs a few passes (`INTERVAL=0`, `LOOPS=n`) and looks at the log and at the restarts that were asked for. The CI job `test`
runs it before the Python tests. To run it by hand:

```bash
bash deploy/docker/tests/test_gpu_watch.sh
```

What the 32 checks cover:

- A healthy GPU: no restart, one state line, the GPU numbers in the log, the alive file touched.
- A failing target: exactly one restart (the cooldown stops a second one), a `warn` state line, the restart logged.
- A target that fails for ever: the number of restarts stops at `MAX_HEALS`, and the stop is reported as an error.
- A target that has just started: not probed, not restarted, state `starting`.
- A target that is not running: not restarted, state `down`.
- Only the local probe fails: no restart, but a warning.
- Both probes fail: the target is still restarted.
- Loki: with a URL, each line is posted with `job=gpu-watch` and the right `level`; without a URL, nothing is posted.
- The model load probe: it asks for the load when the GPU is idle and the model is not loaded; 201 and 409 count as success; it skips when the model is
  loaded, when the GPU load or video memory is high,
  and when the target is starting; a hang, no answer from `/api/ps` or an error status is confirmed by a second try and then restarts Speaches once; its
  restarts share the cap; it runs once per
  interval; `WORK_PROBE=0` turns it off.

The tests were checked by breaking the script on purpose (the failure count, the restart cap and the start-up grace period each changed in turn, and later the
second try of the load probe, its skip when the GPU is busy, and its skip when the model is loaded), and each
break made some of the
checks fail. What the tests cannot do is make the real GPU fail: the restart on a real loss has not been seen yet (section 7).

## 7. What has been seen in production

- 2026-12-18 02:20 UTC: first deploy through CI (commit `50983ad`). The log shows a healthy GPU at 0% load, 34 MiB used, 1.24 W, 47 degrees, state P8, and the
  lines reached Loki.
- No loss has happened since the watcher was deployed. This section should record the first one: the time, the `local=` result, the power state before it,
  what the Windows log said, and
  whether the automatic restart brought the GPU back.

## 8. Limits and next steps

- It has root access to the Docker engine on windows-pc (section 3).
- It watches Speaches only through `nvidia-smi` and the model load. Other faults that leave `nvidia-smi` and the load working are not detected: for example an
  out of memory error during a job, or a
  hang in the middle of a transcription (after the model has loaded) or in the speaker identification. A check that no job has been `picked` for more than a
  few minutes while the GPU load is 0% would
  cover those; it is not built.
- It does not alert. When the webhook for Discord or Slack exists, add a Grafana alert on `{job="gpu-watch", level="error"}` and on a missing heartbeat (no
  line for 10 minutes), and one on
  jobs that stay `picked` for more than a few minutes.
- It does not read the Windows event log. A Windows-side companion (a scheduled task that writes power, logon and display-driver events to a file the watcher
  can send to Loki) would put
  both sides of the story in one place.
- The log lines are plain text. If they need to be filtered by value, add a JSON format and a Loki pipeline.
