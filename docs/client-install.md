# Installing and running the client on a workstation

Last checked: 2026-12-18. This document explains how to install the Echo client on a Linux machine so that it watches one folder, uploads every recording that
appears
there, and puts the transcript next to it. It was written from the first install, on portus, and a real run of a 28.8 minute meeting. How the client works
inside
(registry, extraction, broker calls) is in `remote-client.md`. How the rest of Echo is deployed is in `deployment.md`.

The client is not deployed by CI. You install it on the machine where the recordings are made, with the script in `deploy/client/`.

## 1. What it takes

| Need                  | Notes                                                                                                          |
| --------------------- | -------------------------------------------------------------------------------------------------------------- |
| Linux with systemd    | The client runs as a systemd user service                                                                      |
| `python3` with `venv` | Any recent Python 3. It was installed on Python 3.14. The client needs `httpx`, `pydantic`, `pydantic-settings` and `structlog`; the script installs them |
| `ffmpeg` and `ffprobe` | The client extracts the audio from videos with them                                                            |
| `git`                 | The script installs the committed code of the repository at a given ref                                         |
| Network               | The machine must reach the broker, `http://broker.echo.grid.local:8080` (the name resolves to 10.0.0.66 on the grid) |

No Docker is needed. The Docker image described in `remote-client.md` still works, but it needs a running Docker daemon, and files it creates are owned by
root unless you pass
`--user`.

## 2. Install

From a checkout of the echo repository:

```bash
deploy/client/install.sh
```

By default it watches `~/Desktop/echo-inbox`. Change anything with environment variables:

```bash
INBOX=~/Videos/meetings BROKER_URL=http://broker.echo.grid.local:8080 MOVE_ORIGINAL=false deploy/client/install.sh
```

| Variable        | Default                                  | Meaning                                                                                                  |
| --------------- | ---------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `INBOX`         | `~/Desktop/echo-inbox`                   | The folder to watch. It is created if it does not exist                                                  |
| `BROKER_URL`    | `http://broker.echo.grid.local:8080`     | The broker                                                                                               |
| `INSTALL_DIR`   | `~/.local/share/echo-client`             | The client code and its Python environment                                                               |
| `REGISTRY_DIR`  | `~/.local/share/echo`                    | The upload history (`registry.db`)                                                                       |
| `POLL_INTERVAL` | `30`                                     | Seconds between scans of the folder and between checks of job status                                     |
| `MOVE_ORIGINAL` | `true`                                   | `true` moves the original into the transcript folder when done. `false` leaves the original where it is |
| `REF`           | `HEAD`                                   | The git ref to install. Only committed code is installed, not uncommitted changes                        |

What the script does, in order:

1. Exports `client/` and `shared/audio.py` at `REF` into `INSTALL_DIR` (replacing the previous copy), and writes the commit into `INSTALL_DIR/VERSION`.
2. Creates a Python virtual environment in `INSTALL_DIR/.venv` (once) and installs `client/requirements.txt` into it.
3. Writes the service file `~/.config/systemd/user/echo-client.service` from `deploy/client/echo-client.service.in`, with the settings filled in.
4. Enables and restarts the service, then waits up to 10 seconds for the log line `connected_to_broker`. It exits with an error and a hint if that does not
   come.

Running it again is safe: it updates the code and the service file, restarts the service, and keeps the folder and the upload history. Do not run it while a
file is being
processed, because the restart interrupts the client (see section 6).

## 3. Use it

Put a recording in the inbox. The client scans the folder every `POLL_INTERVAL` seconds.

- It looks at the files directly in the folder, not in subfolders.
- Accepted types: `.mp4`, `.mkv`, `.webm`, `.mov`, `.avi` (video, the audio is extracted) and `.mp3`, `.wav`, `.flac`, `.m4a`, `.ogg` (audio, converted to WAV
  16 kHz mono unless it already is).
- Copy a big file in under a temporary name, then rename it when the copy is complete (`cp file inbox/.tmp && mv inbox/.tmp inbox/file.mkv`). A name that does
  not end in an
  accepted extension is ignored, so the client cannot pick up half a file. Dragging a file in with a file manager on the same disk is a rename and is safe.
- A recording that is also needed elsewhere should be copied in, not moved, if `MOVE_ORIGINAL` is `true`: the client moves the original into the transcript
  folder.

### 3.1 What happens to a file

| Step | Log event (in `journalctl`)                           | What it means                                                                                   |
| ---- | ----------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| 1    | `extracting_audio`, `extraction_complete`             | ffmpeg makes a WAV 16 kHz mono in `/tmp`. About 1.8 MB per minute of recording                  |
| 2    | `uploading_to_broker`, `upload_complete` with `job_id` | The audio is uploaded. The broker queues a job                                                  |
| 3    | `checking_job_status` every `POLL_INTERVAL` seconds   | The client waits. The worker transcribes, then identifies the speakers                          |
| 4    | `job_failed` or the output folder appears             | Done: see section 3.2                                                                           |

### 3.2 The result

When the job succeeds, a folder with the recording's name (without extension) appears in the inbox:

```
echo-inbox/
└── 2026-12-17 16-00-14/
    ├── 2026-12-17 16-00-14.mkv     the original (moved here when MOVE_ORIGINAL=true)
    ├── transcript.json             text, segments with start, end, speaker and words
    ├── transcript.srt              subtitles with speaker labels
    ├── transcript.txt              plain text
    └── metadata.json               job id, duration, language, speakers, processing details
```

If the job fails, the original stays in the inbox, the registry records the error, and the log shows `job_failed`.

### 3.3 How long it takes

Measured on 2026-12-18 with the GTX 1650 on windows-pc, for a 28.8 minute meeting (549 MB MKV):

| Stage                              | Time                                                                        |
| ---------------------------------- | --------------------------------------------------------------------------- |
| Extraction on portus               | under 1 minute (to a 52.7 MB WAV)                                           |
| Upload to the broker               | seconds                                                                     |
| Speech detection                   | about 22 seconds on the CPU of windows-pc                                   |
| Transcription (Whisper small, GPU) | about 2.5 minutes (60 segments)                                             |
| Speaker identification (GPU)       | about 4.6 minutes, with the GPU memory at 3.8 of 4 GB                       |
| Total on the worker                | about 7 minutes for 28.8 minutes of recording                               |

## 4. Look after it

```bash
systemctl --user status echo-client          # is it running?
journalctl --user -u echo-client -f          # follow the log (JSON lines; add | grep -v "HTTP Request" to cut the noise)
journalctl --user -u echo-client --since today | grep -E "job_failed|error"
systemctl --user restart echo-client
systemctl --user stop echo-client            # pause it; files stay in the inbox
```

The service starts when you log in. To start it at boot without a login, run `loginctl enable-linger $USER` once.

The upload history is a SQLite database, `~/.local/share/echo/registry.db`, table `files` (columns include `local_path`, `status`, `job_id`, `file_id`,
`error`). To see it:

```bash
python3 -c "import sqlite3; print(sqlite3.connect('$HOME/.local/share/echo/registry.db').execute('select id,status,job_id,error,local_path from files').fetchall())"
```

### 4.1 Retries, and running a file again

A file whose job failed is retried by the client on its next scan (log event `retrying_failed_file`), with no action from you. A file whose extraction or
upload was cut short
(for example by a restart) is retried too. A file that finished is never sent again.

Do not delete the registry row of a file that is being processed. The client forgets the job it already started, takes the file as new and uploads it again.
This happened on 2026-12-18: the
recording was sent as job 12 and again as job 13, both ran on the GPU, and only job 13 was tracked by the client.

To send a file again on purpose, after it finished, move it out of its transcript folder back into the inbox and delete its row (this is safe, because the
client is idle for that file):

```bash
python3 -c "import sqlite3; c=sqlite3.connect('$HOME/.local/share/echo/registry.db'); c.execute(\"delete from files where local_path like '%your-file-name%'\"); c.commit()"
```

### 4.2 Update the client

Pull the repository, then run `deploy/client/install.sh` again (with the same variables, if you changed them). Check `cat ~/.local/share/echo-client/VERSION`
for the installed commit.

### 4.3 Remove it

```bash
systemctl --user disable --now echo-client
rm ~/.config/systemd/user/echo-client.service && systemctl --user daemon-reload
rm -r ~/.local/share/echo-client            # the code and its environment
rm -r ~/.local/share/echo                   # the upload history; keep it if you may reinstall
```

The inbox and the transcripts are not touched.

## 5. What was set up on portus (2026-12-17)

| Item                | Value                                                                                |
| ------------------- | ------------------------------------------------------------------------------------ |
| Watched folder      | `~/Desktop/echo-inbox`                                                               |
| Install folder      | `~/.local/share/echo-client` (first install: commit `d94dc518`)                      |
| Upload history      | `~/.local/share/echo/registry.db`                                                    |
| Service             | `~/.config/systemd/user/echo-client.service`                                         |
| Settings            | Defaults: poll every 30 seconds, move the original when done                          |

The Desktop of portus holds many OBS recordings. The inbox is a separate folder so that installing the client does not upload them all.

## 6. Problems and limits

- Restarting the client during a job does not lose the job (the broker keeps it), but the client only learns about jobs that its registry knows. A restart
  between "extracting" and
  "upload_complete" leaves a half-done row, and the client sends that file again on its next scan (section 4.1).
- The client does not look inside subfolders.
- In `transcript.srt` and `transcript.txt` the words of a segment are separated by two spaces (the words each carry a leading space and are joined with
  another). It is cosmetic; the cause is in the
  worker's merge step.
- The first run of a 28.8 minute meeting found 5 speakers and `UNKNOWN` for 9 of 195 segments. Whether the speaker labels are right has not been checked
  against the recording.
- The broker reads a whole upload into memory (512 MB). The audio of about 4 hours of recording is around 440 MB, so a recording of many hours may fail at the
  upload. Split it first.
- The progress endpoint of the broker (`/jobs/<id>/progress`) is not reliable: it returns the current time as its update time and changes between stages from
  one request to the next. To
  see real progress, read the worker log on windows-pc (`docker logs echo-worker`).
- When Speaches hangs (section 7), the job stays in "picked" with no progress. Nothing tells the client; it keeps waiting. Restarting Speaches ends the job
  with an error, the client marks the file failed, and then retries it on its next scan.
- The client does not tell you when a transcript is ready. Watch the inbox, or the log.

## 7. What the first run showed

Summary: the client worked first time. The run found a hang in Speaches, and a duplicate upload that I caused by editing the registry by hand. A restart of
Speaches cleared the hang.

The first real run (2026-12-18, job 11 and then job 12, the same recording) found a problem in the worker stack, not in the client:

- Job 11: the worker sent the audio to Speaches, Speaches finished its speech detection (22 seconds) and logged `Loading model Systran/faster-whisper-small`,
  and then nothing happened for more than
  ten minutes. No CPU, no GPU load, no network traffic, all threads idle. The GPU itself was fine (`nvidia-smi` worked, and a CUDA test ran in the same
  container and in a new one),
  and the model files were complete. The stack stayed stuck until Speaches was restarted, which failed the job with "peer closed connection without sending
  complete message body".
- Job 12 (after the restart): the client retried the failed file by itself. Transcription ran at full GPU load (100%, power state P0, about 29 W) and finished
  in about 2.5 minutes, then the speaker
  identification ran for about 4.6 minutes. Idle, the GPU sits in power state P8 at about 1 W; the load takes it to P0 at 26 to 30 W.
- Job 13: the same recording again. I deleted the registry row while job 12 was in flight, so the client forgot it and uploaded the file a second time
  (section 4.1). The worker ran both, one after the
  other, and the client collected job 13. The transcript folder holds job 13's result. Job 12's result stays in the broker and can be deleted.

The `gpu-watch` container did not notice the hang, because it checked only that `nvidia-smi` works and the hang was in the model loading. It now also asks
Speaches to load the model every ten minutes and restarts it when that hangs (`gpu-watch.md`, section 2.0). The container had been restarted about 25 minutes
before job 11,
and job 11 was the first request it received after that. Whether a restart leaves Speaches in a state where the first model load can hang is not known yet.
