#!/bin/bash
# Transcription Watchdog
# Monitors whisper server and handles OOM/sot_sequence errors
# - Restarts services on error
# - Skips files that fail twice

WHISPER_URL="http://gaming-pc.grid.local:9000"
NAS_INBOX="/mnt/storage/portus/recordings/inbox"
CHECK_INTERVAL=30
RETRY_FILE="/tmp/watchdog-retry-tracker.txt"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

get_status() {
    curl -s --max-time 5 "$WHISPER_URL/status" 2>/dev/null
}

restart_whisper() {
    log "Restarting whisper-server..."
    ssh gaming-pc.grid.local "docker restart whisper-server" 2>/dev/null
    sleep 10
}

restart_orchestrator() {
    log "Restarting orchestrator..."
    ssh root@pve.personal.grid.local "pct exec 106 -- systemctl restart transcription-orchestrator" 2>/dev/null
    sleep 5
}

skip_file() {
    local filename="$1"
    local error="$2"
    log "Skipping file: $filename"

    # Create marker file on NAS
    ssh root@pve.personal.grid.local "pct exec 100 -- bash -c 'cat > \"$NAS_INBOX/$filename.transcribed\" << EOF
processed_at: \"$(date -Iseconds)\"
status: skipped
error: \"$error\"
duration: 0
processing_time: 0
speakers: []
EOF'"

    log "Created skip marker for: $filename"
}

get_retry_count() {
    local filename="$1"
    grep -c "^$filename$" "$RETRY_FILE" 2>/dev/null || echo 0
}

add_retry() {
    local filename="$1"
    echo "$filename" >> "$RETRY_FILE"
}

clear_retry() {
    local filename="$1"
    if [ -f "$RETRY_FILE" ]; then
        grep -v "^$filename$" "$RETRY_FILE" > "${RETRY_FILE}.tmp" 2>/dev/null
        mv "${RETRY_FILE}.tmp" "$RETRY_FILE" 2>/dev/null
    fi
}

log "Watchdog started"
log "Monitoring: $WHISPER_URL"
log "Check interval: ${CHECK_INTERVAL}s"

# Initialize retry file
touch "$RETRY_FILE"

last_file=""
last_state=""

while true; do
    status=$(get_status)

    if [ -z "$status" ]; then
        log "WARNING: Cannot reach whisper server"
        sleep $CHECK_INTERVAL
        continue
    fi

    state=$(echo "$status" | jq -r '.state // "unknown"')
    file=$(echo "$status" | jq -r '.file // ""')
    error=$(echo "$status" | jq -r '.error // ""')

    # Check for error state
    if [ "$state" = "error" ] && [ -n "$file" ]; then
        log "ERROR detected: $file - $error"

        # Check if it's OOM or sot_sequence
        if echo "$error" | grep -qiE "(out of memory|CUDA|sot_sequence)"; then
            retry_count=$(get_retry_count "$file")
            log "Retry count for $file: $retry_count"

            if [ "$retry_count" -ge 1 ]; then
                # Already retried once, skip this file
                log "File failed twice, skipping: $file"
                skip_file "$file" "$error"
                clear_retry "$file"
                restart_whisper
                restart_orchestrator
            else
                # First failure, retry
                log "First failure, will retry: $file"
                add_retry "$file"
                restart_whisper
                restart_orchestrator
            fi
        else
            log "Non-retriable error, skipping: $file"
            skip_file "$file" "$error"
            restart_whisper
            restart_orchestrator
        fi

        sleep 15  # Wait for restart to complete
        continue
    fi

    # If processing a new file successfully, clear its retry history
    if [ "$state" = "processing" ] && [ -n "$file" ] && [ "$file" != "$last_file" ]; then
        if [ -n "$last_file" ]; then
            clear_retry "$last_file"
        fi
        last_file="$file"
    fi

    # If completed (idle with different file than last), clear retry
    if [ "$state" = "idle" ] && [ -n "$last_file" ]; then
        clear_retry "$last_file"
        last_file=""
    fi

    sleep $CHECK_INTERVAL
done
