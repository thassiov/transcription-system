# Meeting Transcription System

Automatic transcription of meeting recordings with speaker diarization.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│ PROXMOX LXC                                                     │
│                                                                 │
│  Orchestrator watches Copyparty → sends to Gaming PC → saves   │
│                                                                 │
│  /mnt/copyparty/meetings/                                      │
│    meeting.mp4                                                  │
│    meeting.json  ← full transcription                          │
│    meeting.srt   ← subtitles                                   │
│    meeting.txt   ← plain text                                  │
└─────────────────────────────────────────────────────────────────┘
                              │
                              │ HTTP :9000
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ GAMING PC (Windows + GTX 1650)                                  │
│                                                                 │
│  Whisper Server (WhisperX + speaker diarization)               │
└─────────────────────────────────────────────────────────────────┘
```

## Setup

### Part 1: Gaming PC (Windows)

1. **Install Python 3.11**
   - Download from https://python.org
   - Check "Add Python to PATH"

2. **Install FFmpeg**
   ```powershell
   winget install ffmpeg
   ```

3. **Install Whisper Server**
   ```powershell
   cd whisper-server
   install.bat
   ```

4. **Setup HuggingFace token** (for speaker diarization)
   - Create account: https://huggingface.co
   - Get token: https://huggingface.co/settings/tokens
   - Accept terms: https://huggingface.co/pyannote/speaker-diarization-3.1
   - Edit `.env`:
     ```
     HF_TOKEN=hf_your_token_here
     ```

5. **Start the server**
   ```powershell
   run.bat
   ```

6. **Test it**
   ```powershell
   curl http://localhost:9000/health
   ```

7. **(Optional) Install as Windows service**
   ```powershell
   # Run as Administrator
   install-service.bat
   ```

8. **Configure Windows Firewall**
   - Allow port 9000 through firewall for LAN access
   ```powershell
   # Run as Administrator
   netsh advfirewall firewall add rule name="Whisper Server" dir=in action=allow protocol=tcp localport=9000
   ```

### Part 2: Orchestrator (Docker - Recommended)

1. **Copy files to your server**
   ```bash
   scp -r transcription-system user@server:/opt/
   ```

2. **Configure**
   ```bash
   cd /opt/transcription-system
   nano config/config.yaml
   ```

   Update:
   - `whisper_server.url`: Your gaming PC IP (e.g., `http://192.168.1.100:9000`)

3. **Edit docker-compose.yml volumes**
   ```yaml
   volumes:
     - ./config:/config:ro
     - /mnt/copyparty:/data  # <-- Change to your media path
   ```

4. **Start with Docker**
   ```bash
   make build
   make up
   # Or: docker compose up -d
   ```

5. **Check dashboard**
   - Open http://your-server:8080

6. **Check logs**
   ```bash
   make logs
   # Or: docker compose logs -f
   ```

### Part 2 (Alternative): Manual Install on LXC

1. **Create LXC container**
   - Template: Debian 12 or Ubuntu 22.04
   - RAM: 512MB (minimal processing)
   - Disk: 4GB
   - Mount Copyparty storage

2. **Mount Copyparty** (if not already)
   ```bash
   # Example: NFS mount
   echo "nas:/copyparty /mnt/copyparty nfs defaults 0 0" >> /etc/fstab
   mount -a
   ```

3. **Install orchestrator**
   ```bash
   cd /tmp
   # Copy orchestrator files here, then:
   chmod +x install.sh
   ./install.sh
   ```

4. **Configure**
   ```bash
   nano /etc/transcription-orchestrator/config.yaml
   ```

   Update:
   - `whisper_server.url`: Your gaming PC IP (e.g., `http://192.168.1.100:9000`)
   - `watch.directories`: Your Copyparty path (e.g., `/mnt/copyparty/meetings`)

5. **Start service**
   ```bash
   systemctl start transcription-orchestrator
   systemctl enable transcription-orchestrator
   ```

6. **Check logs**
   ```bash
   journalctl -u transcription-orchestrator -f
   ```

## Usage

1. Record meeting with OBS → save to Copyparty folder
2. Orchestrator detects new file
3. Sends to Gaming PC for transcription
4. Saves results alongside original:

```
meeting_2024-01-07.mp4
meeting_2024-01-07.json         # Full data
meeting_2024-01-07.srt          # Subtitles
meeting_2024-01-07.txt          # Plain text
meeting_2024-01-07.vtt          # Web subtitles
meeting_2024-01-07.mp4.transcribed  # Marker file
```

## Output Formats

### JSON (full data)
```json
{
  "duration": 3600.5,
  "language": "en",
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [
    {
      "start": 0.0,
      "end": 4.5,
      "speaker": "SPEAKER_00",
      "text": "Hello everyone, let's start the meeting."
    }
  ]
}
```

### SRT (subtitles)
```
1
00:00:00,000 --> 00:00:04,500
[SPEAKER_00] Hello everyone, let's start the meeting.
```

### TXT (plain text)
```
# Transcription
# Duration: 3600.5s
# Speakers: SPEAKER_00, SPEAKER_01

[SPEAKER_00] Hello everyone, let's start the meeting.
[SPEAKER_01] Thanks for joining...
```

## API Reference

### Health Check
```
GET http://gaming-pc:9000/health

Response:
{
  "status": "ok",
  "model": "small",
  "device": "cuda",
  "gpu": "NVIDIA GeForce GTX 1650",
  "vram_total": "4.0GB",
  "diarization_available": true
}
```

### Transcribe
```
POST http://gaming-pc:9000/transcribe
Content-Type: multipart/form-data

file: <video/audio file>
diarize: true/false (default: true)
language: auto/en/pt/es/etc (default: auto)

Response:
{
  "success": true,
  "duration": 3600.5,
  "language": "en",
  "processing_time": 450.2,
  "realtime_factor": 8.0,
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [...],
  "text": "Full transcript..."
}
```

## Performance

With GTX 1650 (4GB) + WhisperX small model:

| Audio Length | Processing Time | Notes |
|--------------|-----------------|-------|
| 15 min       | ~2 min          |       |
| 1 hour       | ~8-10 min       |       |
| 2 hours      | ~15-20 min      |       |

## Troubleshooting

### Server won't start
- Check CUDA: `nvidia-smi`
- Check Python: `python --version`
- Check logs: `whisper-server/logs/`

### Out of memory
- Edit `transcribe.py`: Change `MODEL_SIZE = "small"` to `"base"`
- Reduce `BATCH_SIZE` to 4

### Diarization not working
- Check HF_TOKEN in `.env`
- Accept terms at https://huggingface.co/pyannote/speaker-diarization-3.1

### Files not being detected
- Check mount: `ls /mnt/copyparty/meetings`
- Check permissions: orchestrator needs read access
- Check file extensions in config

### Network issues
- Firewall: Allow port 9000
- Check IP: `ping gaming-pc-ip`
- Test: `curl http://gaming-pc:9000/health`
