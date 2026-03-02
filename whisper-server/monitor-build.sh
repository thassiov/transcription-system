#!/bin/bash
# Monitor Docker build and system resources

echo "=== Docker Build Monitor ==="
echo "Started: $(date)"
echo ""

# Check if we're on Windows (via WSL) or Linux
if [[ -f /proc/version ]] && grep -qi microsoft /proc/version; then
    ON_WSL=1
    echo "Environment: WSL"
else
    ON_WSL=0
    echo "Environment: Linux"
fi

echo ""
echo "=== Initial System State ==="
echo "Memory:"
free -h
echo ""
echo "Disk:"
df -h / /mnt/c 2>/dev/null | grep -v tmpfs
echo ""
echo "Docker:"
docker system df 2>/dev/null || echo "Docker not responding"
echo ""
echo "========================================"
echo ""

# Function to log resources
log_resources() {
    echo "[$(date +%H:%M:%S)] MEM: $(free -m | awk '/^Mem:/ {printf "%.1fG/%.1fG (%.0f%%)", $3/1024, $2/1024, $3*100/$2}') | DISK: $(df -h / | awk 'NR==2 {print $3"/"$2" ("$5")"}') | LOAD: $(uptime | awk -F'load average:' '{print $2}' | xargs)"
}

# Monitor in background
while true; do
    log_resources
    sleep 10
done
