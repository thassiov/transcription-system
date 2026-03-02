#!/bin/bash
# Build Docker image with resource monitoring

set -e

BUILD_LOG="/tmp/docker-build-$(date +%Y%m%d-%H%M%S).log"
MONITOR_LOG="/tmp/docker-monitor-$(date +%Y%m%d-%H%M%S).log"

echo "Build log: $BUILD_LOG"
echo "Monitor log: $MONITOR_LOG"
echo ""

# Start resource monitoring in background
bash monitor-build.sh > "$MONITOR_LOG" 2>&1 &
MONITOR_PID=$!
echo "Monitor started (PID: $MONITOR_PID)"

# Trap to ensure we kill the monitor on exit
trap "kill $MONITOR_PID 2>/dev/null; echo ''; echo 'Monitor stopped'; echo 'Logs saved to:'; echo '  Build: $BUILD_LOG'; echo '  Monitor: $MONITOR_LOG'" EXIT

echo ""
echo "=== Starting Docker Build ==="
echo ""

# Run the build
cd "$(dirname "$0")"
docker compose up -d --build whisper-server 2>&1 | tee "$BUILD_LOG"

echo ""
echo "=== Build Complete ==="
