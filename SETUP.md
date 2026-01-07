# Transcription System - Setup Guide

Complete setup instructions for both components.

---

## Part 1: Gaming PC (Windows + GPU)

### Prerequisites

- Windows 10 (version 2004+) or Windows 11
- NVIDIA GPU with updated drivers
- Admin access

### Step 1: Enable WSL2

Open **PowerShell as Administrator** and run:

```powershell
wsl --install
```

This installs:
- WSL2 (Windows Subsystem for Linux)
- Ubuntu (default distro)

**Reboot your PC when prompted.**

After reboot, Ubuntu will open automatically and ask you to create a username/password. This is just for the Linux side - pick something simple.

### Step 2: Verify WSL2 is working

Open PowerShell (normal, not admin):

```powershell
wsl --version
```

Should show WSL version 2.x.x

### Step 3: Install Docker Desktop

1. Download from: https://www.docker.com/products/docker-desktop/
2. Run installer
3. **Important:** During install, ensure "Use WSL 2 instead of Hyper-V" is checked
4. Reboot if prompted

### Step 4: Enable GPU support in Docker Desktop

1. Open **Docker Desktop**
2. Go to **Settings** (gear icon)
3. Go to **Resources** → **WSL Integration**
4. Enable integration with your Ubuntu distro
5. Click **Apply & Restart**

### Step 5: Verify GPU access in Docker

Open PowerShell and run:

```powershell
docker run --rm --gpus all nvidia/cuda:11.8-base-ubuntu22.04 nvidia-smi
```

You should see your GPU info (GTX 1650). If this fails:
- Make sure NVIDIA drivers are updated
- Restart Docker Desktop
- Try: `wsl --shutdown` then restart Docker

### Step 6: Get the whisper-server files

Option A - Copy from your repo:
```powershell
# Copy whisper-server folder to somewhere convenient
copy-item -Recurse "path\to\transcription-system\whisper-server" "C:\whisper-server"
cd C:\whisper-server
```

Option B - If you have the repo on GitHub:
```powershell
git clone https://github.com/youruser/transcription-system.git
cd transcription-system\whisper-server
```

### Step 7: Configure HuggingFace token (for speaker diarization)

1. Create account: https://huggingface.co
2. Get token: https://huggingface.co/settings/tokens
3. Accept model terms: https://huggingface.co/pyannote/speaker-diarization-3.1

Create `.env` file in the whisper-server folder:

```
HF_TOKEN=hf_your_token_here
```

### Step 8: Build and run

```powershell
cd C:\whisper-server

# Build the image (takes 10-15 min first time, downloads ~8GB)
docker compose build

# Start the server
docker compose up -d

# Check logs
docker compose logs -f
```

### Step 9: Verify it's working

```powershell
curl http://localhost:9000/health
```

Should return:
```json
{
  "status": "ok",
  "model": "small",
  "device": "cuda",
  "gpu": "NVIDIA GeForce GTX 1650",
  ...
}
```

### Step 10: Configure Windows Firewall

Allow other machines on your LAN to reach port 9000:

```powershell
# Run as Administrator
netsh advfirewall firewall add rule name="Whisper Server" dir=in action=allow protocol=tcp localport=9000
```

### Step 11: Get your PC's IP address

```powershell
ipconfig
```

Look for your LAN IP (usually `192.168.x.x`). You'll need this for the orchestrator config.

---

## Part 2: Linux Server (Orchestrator)

You can run the orchestrator on any Linux machine with Docker. Below are two options:

- **Option A:** Proxmox LXC (lightweight container on your Proxmox server)
- **Option B:** Any Linux machine (VM, bare metal, your local dev machine)

---

### Option A: Proxmox LXC Setup

#### Step 1: Create the LXC container

In Proxmox UI:

1. Click **Create CT**
2. Fill in:
   - **Hostname:** `transcription-orchestrator`
   - **Template:** Debian 12 or Ubuntu 22.04
   - **Disk:** 8GB (for Docker images)
   - **CPU:** 1 core
   - **RAM:** 512MB - 1GB
   - **Network:** DHCP or static IP on your LAN

3. **Before starting**, enable nesting for Docker support:
   - Select the LXC → **Options** → **Features**
   - Check **nesting=1**
   - Or via CLI on Proxmox host:
     ```bash
     pct set <CTID> --features nesting=1
     ```

4. Start the LXC

#### Step 2: Mount your media storage

Choose based on where your files are stored:

**Option A: Bind mount from Proxmox host (same node)**

Best when Copyparty and orchestrator are LXCs on the same Proxmox node.

On the Proxmox host (not inside LXC):

```bash
# Create shared directory on Proxmox host
mkdir -p /mnt/storage/transcriptions

# Stop both LXCs
pct stop 100  # Copyparty LXC (replace with your CT ID)
pct stop 101  # Orchestrator LXC (replace with your CT ID)

# Add bind mount to Copyparty LXC
pct set 100 -mp0 /mnt/storage/transcriptions,mp=/data/transcriptions

# Add bind mount to Orchestrator LXC
pct set 101 -mp0 /mnt/storage/transcriptions,mp=/mnt/media

# Start both LXCs
pct start 100
pct start 101
```

Or edit configs directly in `/etc/pve/lxc/<CTID>.conf`:

```bash
# Copyparty LXC config
mp0: /mnt/storage/transcriptions,mp=/data/transcriptions

# Orchestrator LXC config
mp0: /mnt/storage/transcriptions,mp=/mnt/media
```

Both LXCs now see the same files. Uploads to Copyparty appear instantly for the orchestrator.

**Option B: NFS mount from NAS**

If your recordings are on a separate NAS:

```bash
# Inside the orchestrator LXC
apt update && apt install -y nfs-common
mkdir -p /mnt/media
echo "nas-ip:/path/to/media /mnt/media nfs defaults 0 0" >> /etc/fstab
mount -a
```

**Option C: NFS from another LXC**

If Copyparty LXC should export to orchestrator LXC:

```bash
# On Copyparty LXC - export the directory
apt install -y nfs-kernel-server
echo "/data/transcriptions 192.168.1.0/24(rw,sync,no_subtree_check)" >> /etc/exports
exportfs -a
systemctl enable nfs-server

# On Orchestrator LXC - mount it
apt install -y nfs-common
mkdir -p /mnt/media
echo "copyparty-lxc-ip:/data/transcriptions /mnt/media nfs defaults 0 0" >> /etc/fstab
mount -a
```

#### Step 3: Continue with Docker installation below

---

### Option B: Any Linux Machine

Works on any Debian/Ubuntu machine, WSL2, or your local dev box.

---

### Step 1: Install Docker (if not already)

For Debian/Ubuntu:

```bash
# Install Docker
curl -fsSL https://get.docker.com | sh

# Add your user to docker group (logout/login after)
sudo usermod -aG docker $USER

# Verify
docker --version
```

### Step 2: Get the orchestrator files

```bash
# Create directory
sudo mkdir -p /opt/transcription-system
cd /opt/transcription-system

# Option A: Copy files from your machine
# scp -r user@your-machine:path/to/transcription-system/* .

# Option B: Clone from GitHub
# git clone https://github.com/youruser/transcription-system.git .
```

### Step 3: Configure

Edit the config file:

```bash
nano config/config.yaml
```

Update the whisper server URL with your Gaming PC's IP:

```yaml
whisper_server:
  url: "http://192.168.1.XXX:9000"  # <-- Your gaming PC IP
```

### Step 4: Configure volume mount

Edit docker-compose.yml:

```bash
nano docker-compose.yml
```

Change the data volume to your media path:

```yaml
volumes:
  - ./config:/config:ro
  - /path/to/your/media:/data    # <-- Your recordings folder
```

### Step 5: Build and run

```bash
# Build
docker compose build

# Start
docker compose up -d

# Check logs
docker compose logs -f orchestrator
```

### Step 6: Verify

Open dashboard in browser:

```
http://your-server-ip:8080
```

You should see:
- Server status: Online (green)
- Your pending files listed
- GPU info from the gaming PC

### Step 7: Test end-to-end

1. Drop a test video file in your media folder
2. Watch the dashboard - it should pick it up
3. File gets sent to Gaming PC for transcription
4. Results appear next to original file

---

## Quick Reference

### Commands - Gaming PC (Windows)

```powershell
# Start server
cd C:\whisper-server
docker compose up -d

# Stop server
docker compose down

# View logs
docker compose logs -f

# Rebuild (after updates)
docker compose build
docker compose up -d

# Check GPU
docker run --rm --gpus all nvidia/cuda:11.8-base-ubuntu22.04 nvidia-smi

# Full reset
docker compose down -v --rmi all
docker compose build
docker compose up -d
```

### Commands - Linux Server

```bash
# Start orchestrator
cd /opt/transcription-system
docker compose up -d

# Stop
docker compose down

# View logs
docker compose logs -f orchestrator

# Or use Makefile
make up
make down
make logs
```

### Ports

| Service | Port | Purpose |
|---------|------|---------|
| Whisper Server | 9000 | Transcription API |
| Orchestrator Dashboard | 8080 | Web UI |

### Troubleshooting

**GPU not detected in Docker:**
```powershell
wsl --shutdown
# Restart Docker Desktop
# Try again
```

**Orchestrator can't reach whisper server:**
- Check Gaming PC firewall (port 9000)
- Verify IP address is correct
- Test: `curl http://GAMING-PC-IP:9000/health`

**Out of GPU memory:**
Edit `whisper-server/transcribe.py` before building:
```python
MODEL_SIZE = "base"  # smaller than "small"
BATCH_SIZE = 4       # reduce from 8
```

Then rebuild: `docker compose build`
