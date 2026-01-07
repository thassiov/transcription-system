#!/bin/bash
#
# Transcription Orchestrator - Installation Script
# Run this on your Proxmox LXC (Debian/Ubuntu)
#

set -e

echo "============================================"
echo " Transcription Orchestrator - Installer"
echo "============================================"
echo

# Check root
if [ "$EUID" -ne 0 ]; then
    echo "Please run as root (sudo)"
    exit 1
fi

# Variables
INSTALL_DIR="/opt/transcription-orchestrator"
CONFIG_DIR="/etc/transcription-orchestrator"
LOG_DIR="/var/log/transcription-orchestrator"
SERVICE_USER="transcription"

echo "[1/7] Installing system dependencies..."
apt-get update
apt-get install -y python3 python3-pip python3-venv

echo
echo "[2/7] Creating service user..."
if ! id "$SERVICE_USER" &>/dev/null; then
    useradd --system --no-create-home --shell /bin/false "$SERVICE_USER"
fi

echo
echo "[3/7] Creating directories..."
mkdir -p "$INSTALL_DIR"
mkdir -p "$CONFIG_DIR"
mkdir -p "$LOG_DIR"

echo
echo "[4/7] Copying application files..."
cp watcher.py "$INSTALL_DIR/"
cp client.py "$INSTALL_DIR/"
cp formatter.py "$INSTALL_DIR/"
cp dashboard.py "$INSTALL_DIR/"
cp requirements.txt "$INSTALL_DIR/"

echo
echo "[5/7] Setting up Python virtual environment..."
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip
"$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"

echo
echo "[6/7] Installing configuration..."
if [ ! -f "$CONFIG_DIR/config.yaml" ]; then
    cp config.yaml "$CONFIG_DIR/config.yaml"
    echo ">>> IMPORTANT: Edit $CONFIG_DIR/config.yaml with your settings!"
else
    echo "Config already exists, skipping..."
fi

echo
echo "[7/7] Installing systemd service..."
cp transcription-orchestrator.service /etc/systemd/system/
systemctl daemon-reload

# Set permissions
chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR"
chown -R "$SERVICE_USER:$SERVICE_USER" "$LOG_DIR"
chown -R root:root "$CONFIG_DIR"
chmod 644 "$CONFIG_DIR/config.yaml"

echo
echo "============================================"
echo " Installation Complete!"
echo "============================================"
echo
echo "Next steps:"
echo
echo "1. Edit the configuration:"
echo "   nano $CONFIG_DIR/config.yaml"
echo
echo "   - Set your gaming PC IP in whisper_server.url"
echo "   - Set your Copyparty path in watch.directories"
echo
echo "2. Make sure the Copyparty mount is accessible:"
echo "   ls /mnt/copyparty/meetings"
echo
echo "3. Start the service:"
echo "   systemctl start transcription-orchestrator"
echo "   systemctl enable transcription-orchestrator  # start on boot"
echo
echo "4. Check status:"
echo "   systemctl status transcription-orchestrator"
echo "   journalctl -u transcription-orchestrator -f"
echo
