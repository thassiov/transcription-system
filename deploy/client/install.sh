#!/usr/bin/env bash
# Installs the Echo client on this machine as a systemd user service that watches one folder.
# No Docker needed. Run it again to update: it replaces the client code, keeps the registry and the folder, and restarts the service.
#
#   deploy/client/install.sh                      # watches ~/Desktop/echo-inbox
#   INBOX=~/Videos/meetings deploy/client/install.sh
#
# Settings (environment variables, defaults in brackets):
#   INBOX          folder to watch                      [~/Desktop/echo-inbox]
#   BROKER_URL     the broker                           [http://broker.echo.grid.local:8080]
#   INSTALL_DIR    where the client and its venv go     [~/.local/share/echo-client]
#   REGISTRY_DIR   where the upload history is kept     [~/.local/share/echo]
#   POLL_INTERVAL  seconds between scans                [30]
#   MOVE_ORIGINAL  true: move the original into the transcript folder, false: leave it   [true]
#   REF            git ref of the repository to install [HEAD]
#
# It installs the committed code at REF, not uncommitted changes. Needs python3 (with venv), ffmpeg and git.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
INBOX=${INBOX:-$HOME/Desktop/echo-inbox}
BROKER_URL=${BROKER_URL:-http://broker.echo.grid.local:8080}
INSTALL_DIR=${INSTALL_DIR:-$HOME/.local/share/echo-client}
REGISTRY_DIR=${REGISTRY_DIR:-$HOME/.local/share/echo}
POLL_INTERVAL=${POLL_INTERVAL:-30}
MOVE_ORIGINAL=${MOVE_ORIGINAL:-true}
REF=${REF:-HEAD}
UNIT_DIR=$HOME/.config/systemd/user

for c in python3 ffmpeg ffprobe git systemctl; do command -v "$c" >/dev/null || { echo "missing: $c"; exit 1; }; done

echo "== code: $(git -C "$REPO" rev-parse --short=8 "$REF") -> $INSTALL_DIR"
mkdir -p "$INSTALL_DIR" "$INBOX" "$REGISTRY_DIR" "$UNIT_DIR"
rm -rf "$INSTALL_DIR/client" "$INSTALL_DIR/shared"
git -C "$REPO" archive "$REF" client shared/__init__.py shared/audio.py | tar -x -C "$INSTALL_DIR"
rm -rf "$INSTALL_DIR/client/tests" "$INSTALL_DIR/client/Dockerfile"
git -C "$REPO" rev-parse --short=8 "$REF" > "$INSTALL_DIR/VERSION"

echo "== python environment"
[ -x "$INSTALL_DIR/.venv/bin/python" ] || python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$INSTALL_DIR/client/requirements.txt"

echo "== service"
sed -e "s|@INSTALL_DIR@|$INSTALL_DIR|g" -e "s|@INBOX@|$INBOX|g" -e "s|@BROKER_URL@|$BROKER_URL|g" \
    -e "s|@REGISTRY_DIR@|$REGISTRY_DIR|g" -e "s|@POLL_INTERVAL@|$POLL_INTERVAL|g" -e "s|@MOVE_ORIGINAL@|$MOVE_ORIGINAL|g" \
    "$REPO/deploy/client/echo-client.service.in" > "$UNIT_DIR/echo-client.service"
systemctl --user daemon-reload
systemctl --user enable echo-client.service >/dev/null 2>&1
systemctl --user restart echo-client.service

echo "== check"
for i in $(seq 1 10); do
  journalctl --user -u echo-client --no-pager --since "-1 min" 2>/dev/null | grep -q connected_to_broker && { echo "connected to $BROKER_URL, watching $INBOX"; exit 0; }
  sleep 1
done
echo "the service did not report a connection; look at: journalctl --user -u echo-client -n 30"
exit 1
