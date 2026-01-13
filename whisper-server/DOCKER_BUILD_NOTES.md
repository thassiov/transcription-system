# Docker Build Issues & Solutions

## Issue 1: SSH + Docker Desktop Credential Helper (SOLVED)

### Problem
When running `docker pull` or `docker compose build` via SSH, Docker fails with:
```
error getting credentials - err: exit status 1, out: `A specified logon session does not exist. It may already have been terminated.`
```

### Root Cause
- Docker Desktop on Windows uses `docker-credential-desktop.exe` to access Windows Credential Manager
- SSH sessions don't have access to Windows Credential Manager (requires interactive logon session)
- This happens even for **public images** that don't need authentication
- Docker tries to check credentials BEFORE realizing the image is public

### Solution
Create a Docker config in WSL that bypasses the Windows credential helper:

```bash
# On the Windows machine (via SSH):
ssh gaming-pc 'wsl -d Ubuntu -- bash -c "mkdir -p ~/.docker && echo {\"auths\":{}} > ~/.docker/config.json"'
```

Then run docker commands through WSL instead of Windows:
```bash
# Instead of:
ssh gaming-pc 'docker pull nvidia/cuda:11.8.0-runtime-ubuntu22.04'

# Use:
ssh gaming-pc 'wsl -d Ubuntu -- docker pull nvidia/cuda:11.8.0-runtime-ubuntu22.04'

# For docker compose:
ssh gaming-pc 'wsl -d Ubuntu -- bash -c "cd /mnt/c/path/to/project && docker compose up -d --build"'
```

### Why This Works
- WSL's docker command reads `~/.docker/config.json` (in WSL, not Windows)
- Setting `{"auths":{}}` tells Docker there are no stored credentials
- Docker then pulls public images anonymously without trying the broken credential helper

---

## Issue 2: Disk Space Exhaustion (SOLVED)

### Problem
The original Dockerfile repeatedly failed during PyTorch installation (Step 5/8), specifically when downloading nvidia-cudnn-cu11 (663.9 MB). Multiple attempts resulted in:

1. Build failure with exit code 1
2. WSL becoming unresponsive after failures
3. Required WSL restarts to recover

### Failed Downloads
The build successfully downloaded most packages (3.5+ GB) before failing:
- torch 2.5.1 (838.4 MB) ✓
- nvidia-cublas (417.9 MB) ✓
- nvidia-cusparse (204.1 MB) ✓
- triton (209.5 MB) ✓
- nvidia-cufft (168.4 MB) ✓
- nvidia-nccl (147.8 MB) ✓
- nvidia-cusolver (128.2 MB) ✓
- **nvidia-cudnn-cu11 (663.9 MB) ❌** ← Failure point

## Root Causes
1. **Large downloads**: Installing PyTorch from scratch requires downloading 4+ GB of CUDA libraries
2. **Network timeouts**: Large files (663 MB+) timing out during download
3. **WSL resource limits**: Memory/disk constraints causing build failures
4. **Build inefficiency**: Repeating the same large downloads on every build attempt

## Solution: Use Pre-built PyTorch Image

### Original Dockerfile (Problematic)
```dockerfile
FROM nvidia/cuda:11.8.0-runtime-ubuntu22.04
# ...
RUN pip install --no-cache-dir \
    torch==2.5.1 \
    torchaudio==2.5.1 \
    --index-url https://download.pytorch.org/whl/cu118  # ← Downloads 4+ GB
```

### Optimized Dockerfile (Recommended)
```dockerfile
FROM pytorch/pytorch:2.5.1-cuda11.8-cudnn9-runtime  # ← PyTorch pre-installed!
# ...
RUN pip install --no-cache-dir \
    omegaconf \
    whisperx \
    flask \
    flask-cors \
    python-dotenv  # ← Only install what's needed
```

## Benefits of Optimized Approach
1. **Faster builds**: Skip 4+ GB of downloads
2. **More reliable**: No large file download failures
3. **Better caching**: Docker layers cached efficiently
4. **Official image**: Maintained by PyTorch team
5. **Same result**: PyTorch 2.5.1 + CUDA 11.8 + cuDNN 9

## How to Use Optimized Dockerfile

### Option 1: Replace existing Dockerfile
```bash
cd whisper-server
cp Dockerfile Dockerfile.original  # Backup
cp Dockerfile.optimized Dockerfile
```

### Option 2: Build with specific file
```bash
docker build -f Dockerfile.optimized -t whisper-server .
```

### Option 3: Update docker-compose.yml
```yaml
services:
  whisper-server:
    build:
      context: .
      dockerfile: Dockerfile.optimized
```

## Testing the Fix
After applying the optimized Dockerfile:

```bash
# On Windows (PowerShell)
cd C:\grid.local\transcription-system\whisper-server
docker build -f Dockerfile.optimized -t whisper-server .

# Or with docker-compose (after updating yaml)
docker compose up -d --build whisper-server
```

Expected result:
- Much faster build (minutes vs hours)
- No large download failures
- WSL remains stable

## Verification
Once built, test the container:
```bash
# Health check
curl http://localhost:9000/health

# Should return:
{
  "status": "ok",
  "model": "small",
  "device": "cuda",
  "gpu": "NVIDIA GeForce GTX 1650",
  ...
}
```

---

## Build Success (2026-01-12)

### What Worked
The **original Dockerfile** (nvidia/cuda base) built successfully after:

1. **Freed disk space** - C: drive was 99% full (3 GB free). Deleted:
   - God of War installer (8 GB + 6.4 GB archive)
   - Arch Linux ISO (1.1 GB)
   - Freed ~10 GB total

2. **Fixed SSH credential issue** - Created WSL Docker config:
   ```bash
   ssh gaming-pc 'wsl -d Ubuntu -- bash -c "mkdir -p ~/.docker && echo {\"auths\":{}} > ~/.docker/config.json"'
   ```

3. **Ran build via WSL** - Bypassed Windows credential helper:
   ```bash
   ssh gaming-pc 'wsl -d Ubuntu -- bash -c "cd /mnt/c/grid.local/transcription-system/whisper-server && docker compose up -d --build whisper-server"'
   ```

### Final Container Status
```
Container: whisper-server (healthy)
Image: whisper-server-whisper-server:latest (25.7 GB)
Port: 9000 → 9000

Health endpoint response:
{
  "status": "ok",
  "model": "small",
  "device": "cuda",
  "gpu": "NVIDIA GeForce GTX 1650",
  "vram_total": "4.0GB",
  "vram_free": "4.0GB",
  "compute_type": "float16",
  "diarization_available": true
}
```

### Key Lesson
The original build failures were caused by **disk space exhaustion**, not download timeouts. The cudnn download kept failing because there wasn't enough space to store the downloaded packages. Once disk space was freed and the credential issue was bypassed, the build completed successfully.

---

## WSL Location

WSL distributions have been moved to D: drive to free space on C:.

**Location**: `D:\WSL\`
- `D:\WSL\Ubuntu\` - Ubuntu distribution
- Docker Desktop auto-manages its own distribution

**To move WSL to another drive** (if needed again):
```powershell
# Export
wsl --export Ubuntu D:\WSL\ubuntu-backup.tar

# Unregister (frees space)
wsl --unregister Ubuntu

# Import to new location
wsl --import Ubuntu D:\WSL\Ubuntu D:\WSL\ubuntu-backup.tar

# Set as default
wsl --set-default Ubuntu
```

---

## Issue 3: PyTorch 2.6+ weights_only Error (SOLVED)

### Problem
Transcription fails with error:
```
Weights only load failed. Unsupported global: GLOBAL omegaconf.listconfig.ListConfig was not an allowed global by default.
```

### Root Cause
- PyTorch 2.6+ changed `torch.load()` default from `weights_only=False` to `weights_only=True`
- This is a security measure to prevent arbitrary code execution from untrusted model files
- WhisperX/pyannote models contain OmegaConf config objects not in PyTorch's safe list
- whisperx upgrades PyTorch from 2.5.1 to 2.8.0 during install

### Failed Attempts
1. `torch.serialization.add_safe_globals()` - endless whack-a-mole with types
2. Monkey-patching `torch.load` - libraries cache the original before patch runs
3. `sitecustomize.py` - runs after torch is already imported
4. Pinning PyTorch to 2.5.1 - requires full rebuild

### Solution
Set environment variable in docker-compose.yml:
```yaml
environment:
  - TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=true
```

This forces PyTorch to use `weights_only=False` globally. No rebuild required.

### Reference
- [WhisperX Issue #1304](https://github.com/m-bain/whisperX/issues/1304)

---

## Issue 4: Slow Development Iteration (SOLVED)

### Problem
Any code change to `server.py` or `transcribe.py` required full Docker rebuild (~30 min).

### Solution
Add volume mounts in docker-compose.yml:
```yaml
volumes:
  - ./server.py:/app/server.py:ro
  - ./transcribe.py:/app/transcribe.py:ro
```

Now code changes just need:
```bash
docker compose restart whisper-server  # ~10 seconds
```
