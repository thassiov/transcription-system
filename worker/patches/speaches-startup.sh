#!/bin/bash
# Speaches startup script - downloads required models and starts server
#
# This script:
# 1. Starts a status server on port 8001 for worker to query
# 2. Downloads required models (whisper, wespeaker, segmentation) if not cached
# 3. Applies streaming patches (SegmentEvent/DoneEvent)
# 4. Creates /tmp/speaches-ready marker file
# 5. Starts the speaches server
#
# Models are cached in /home/ubuntu/.cache/huggingface/hub (Docker volume)
# and persist across restarts.
#
# Status API (port 8001):
#   GET /status -> {"status": "initializing|ready", "step": "...", "message": "..."}
#
# Healthcheck: The container is only "healthy" when /tmp/speaches-ready exists
# AND speaches responds to /health. This ensures models are downloaded and
# patches are applied before dependent services start.

set -e

SPEACHES_PORT="${SPEACHES_PORT:-8000}"
STATUS_PORT="${STATUS_PORT:-8001}"
WHISPER_MODEL="${WHISPER__MODEL:-Systran/faster-whisper-small}"
HF_CACHE="/home/ubuntu/.cache/huggingface/hub"
READY_FILE="/tmp/speaches-ready"
STATUS_FILE="/tmp/speaches-status.json"
SPEACHES_LOG="/tmp/speaches.log"

# Speaches server command (uvicorn with factory)
SPEACHES_CMD="uvicorn --factory speaches.main:create_app --host 0.0.0.0 --port $SPEACHES_PORT"

# Remove ready/status files on startup (in case of restart)
rm -f "$READY_FILE" "$STATUS_FILE"

# Models required for diarization (hardcoded in speaches source)
DIARIZATION_MODELS=(
    "Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "fedirz/segmentation_community_1"
)

# All models for status reporting
ALL_MODELS=("$WHISPER_MODEL" "${DIARIZATION_MODELS[@]}")
TOTAL_MODELS=${#ALL_MODELS[@]}

log() {
    echo "[speaches-startup] $(date '+%Y-%m-%d %H:%M:%S') $*"
}

update_status() {
    local status="$1"
    local step="$2"
    local message="$3"
    local model_index="${4:-0}"
    local model_name="${5:-}"
    local error_detail="${6:-}"
    
    local error_json="null"
    if [ -n "$error_detail" ]; then
        # Escape quotes in error message
        error_detail=$(echo "$error_detail" | sed 's/"/\\"/g' | head -c 200)
        error_json="\"$error_detail\""
    fi
    
    cat > "$STATUS_FILE" << EOF
{
  "status": "$status",
  "step": "$step",
  "message": "$message",
  "models": {
    "total": $TOTAL_MODELS,
    "completed": $model_index,
    "current": "$model_name"
  },
  "download": null,
  "error": $error_json
}
EOF
    log "$message"
}

update_status_with_progress() {
    local status="$1"
    local step="$2"
    local message="$3"
    local model_index="${4:-0}"
    local model_name="${5:-}"
    local pct="${6:-0}"
    local files="${7:-}"
    
    local files_done=0
    local files_total=0
    if [ -n "$files" ]; then
        files_done="${files%%/*}"
        files_total="${files##*/}"
    fi
    
    cat > "$STATUS_FILE" << EOF
{
  "status": "$status",
  "step": "$step",
  "message": "$message",
  "models": {
    "total": $TOTAL_MODELS,
    "completed": $model_index,
    "current": "$model_name"
  },
  "download": {
    "percent": $pct,
    "files_done": $files_done,
    "files_total": $files_total
  },
  "error": null
}
EOF
    log "$message"
}

check_model_cached() {
    local model_id="$1"
    # HuggingFace cache format: models--{org}--{model} (/ replaced with --)
    local cache_dir="$HF_CACHE/models--${model_id//\//--}"
    [ -d "$cache_dir" ]
}

parse_hf_progress() {
    # Parse HuggingFace download progress from log file
    # Returns: "files_done/files_total|percentage" or empty if not found
    local log_file="$1"
    local model_id="$2"
    
    # Look for lines like: "Fetching 5 files:  60%|██████    | 3/5 [00:43<00:32, 16.18s/it]"
    # tqdm outputs these with carriage returns, but in non-TTY mode they become separate lines
    # Also look for partial matches with [A escape codes
    local progress_line
    progress_line=$(grep -aoE "Fetching [0-9]+ files:[^]]*\]" "$log_file" 2>/dev/null | tail -1)
    
    if [ -n "$progress_line" ]; then
        # Extract percentage (e.g., "60%")
        local pct
        pct=$(echo "$progress_line" | grep -oE '[0-9]+%' | head -1 | tr -d '%')
        
        # Extract files progress (e.g., "3/5")
        local files
        files=$(echo "$progress_line" | grep -oE '\| [0-9]+/[0-9]+' | grep -oE '[0-9]+/[0-9]+' | head -1)
        
        if [ -n "$pct" ] && [ -n "$files" ]; then
            echo "${files}|${pct}"
            return 0
        fi
    fi
    
    return 1
}

# Background process that monitors log and updates status file with download progress
start_progress_monitor() {
    local model_id="$1"
    local model_index="$2"
    
    (
        while true; do
            sleep 1
            if [ ! -f "$SPEACHES_LOG" ]; then
                continue
            fi
            
            local progress_info
            progress_info=$(parse_hf_progress "$SPEACHES_LOG" "$model_id")
            
            if [ -n "$progress_info" ]; then
                local files_progress="${progress_info%%|*}"
                local pct="${progress_info##*|}"
                local files_done="${files_progress%%/*}"
                local files_total="${files_progress##*/}"
                
                # Write directly to status file (atomic via temp file)
                cat > "${STATUS_FILE}.tmp" << EOF
{
  "status": "initializing",
  "step": "downloading",
  "message": "Downloading $model_id: ${pct}% (${files_progress} files)",
  "models": {
    "total": $TOTAL_MODELS,
    "completed": $((model_index - 1)),
    "current": "$model_id"
  },
  "download": {
    "percent": $pct,
    "files_done": $files_done,
    "files_total": $files_total
  },
  "error": null
}
EOF
                mv "${STATUS_FILE}.tmp" "$STATUS_FILE" 2>/dev/null
            fi
        done
    ) &
    echo $!
}

download_model() {
    local model_id="$1"
    local model_index="$2"
    local start_time=$(date +%s)
    
    if check_model_cached "$model_id"; then
        update_status "initializing" "model_cached" "Model already cached: $model_id" "$model_index" "$model_id"
        return 0
    fi
    
    update_status "initializing" "downloading" "Downloading model: $model_id (starting...)" "$((model_index - 1))" "$model_id"
    
    # Clear log for fresh progress tracking
    > "$SPEACHES_LOG.progress"
    
    # Start background progress monitor
    local monitor_pid
    monitor_pid=$(start_progress_monitor "$model_id" "$model_index")
    
    # Trigger download via API (this blocks until complete in speaches)
    curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model_id" > /dev/null 2>&1 &
    local curl_pid=$!
    
    # Wait for download to complete
    local waited=0
    local last_error=""
    while kill -0 $curl_pid 2>/dev/null && [ $waited -lt 1800 ]; do
        sleep 1
        waited=$((waited + 1))
        
        # Update status with elapsed time if no progress detected
        if [ $((waited % 5)) -eq 0 ]; then
            local progress_info
            progress_info=$(parse_hf_progress "$SPEACHES_LOG" "$model_id")
            if [ -z "$progress_info" ]; then
                update_status "initializing" "downloading" "Downloading $model_id... (${waited}s elapsed)" "$((model_index - 1))" "$model_id"
            fi
        fi
    done
    
    # Kill progress monitor
    kill $monitor_pid 2>/dev/null || true
    
    # Small delay for filesystem sync
    sleep 1
    
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    
    if check_model_cached "$model_id"; then
        update_status_with_progress "initializing" "model_complete" \
            "Model downloaded: $model_id (${duration}s)" "$model_index" "$model_id" "100" ""
        return 0
    else
        # Check for errors in speaches log
        last_error=$(grep -iE "error|failed|exception|401|403|404" "$SPEACHES_LOG" 2>/dev/null | tail -1)
        if [ -n "$last_error" ]; then
            update_status "error" "download_failed" "Download failed for $model_id" "$model_index" "$model_id" "$last_error"
        else
            update_status "error" "download_timeout" "Download timed out for $model_id after ${waited}s" "$model_index" "$model_id" "No error details available"
        fi
        return 1
    fi
}

update_status "initializing" "starting" "Speaches startup beginning"

log "=== Speaches Startup ==="
log "Whisper model: $WHISPER_MODEL"
log "Diarization models: ${DIARIZATION_MODELS[*]}"
log "Cache directory: $HF_CACHE"
log "Status API: http://localhost:$STATUS_PORT/status"

# Start status server in background
if [ -f /patches/speaches-status-server.py ]; then
    python3 /patches/speaches-status-server.py &
    STATUS_SERVER_PID=$!
    log "Status server started on port $STATUS_PORT (PID: $STATUS_SERVER_PID)"
fi

# Check what's already cached
update_status "initializing" "checking_cache" "Checking cached models..."
if [ -d "$HF_CACHE" ]; then
    cached_count=$(ls -1 "$HF_CACHE" 2>/dev/null | grep -c "^models--" || echo 0)
    log "Found $cached_count cached model(s)"
    ls -1 "$HF_CACHE" 2>/dev/null | grep "^models--" | while read -r dir; do
        log "  - ${dir#models--}" | tr '-' '/'
    done
else
    log "No cache directory yet, will download all models"
fi

# Start speaches in background for model downloads
# Redirect output to log file for progress parsing
update_status "initializing" "starting_server" "Starting speaches server..."
$SPEACHES_CMD >> "$SPEACHES_LOG" 2>&1 &
SERVER_PID=$!
log "Speaches started with PID: $SERVER_PID"

# Tail log in background so it appears in docker logs
tail -f "$SPEACHES_LOG" 2>/dev/null &
TAIL_PID=$!

# Wait for server to be ready
for i in {1..60}; do
    if curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
        update_status "initializing" "server_ready" "Speaches server ready after ${i}s"
        break
    fi
    if ! kill -0 $SERVER_PID 2>/dev/null; then
        update_status "error" "server_died" "ERROR: Server process died"
        exit 1
    fi
    sleep 1
done

if ! curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
    update_status "error" "server_timeout" "ERROR: Server failed to start within 60s"
    exit 1
fi

# Download models
update_status "initializing" "downloading_models" "Starting model downloads ($TOTAL_MODELS models)"

model_index=1
download_model "$WHISPER_MODEL" "$model_index"
model_index=$((model_index + 1))

for model in "${DIARIZATION_MODELS[@]}"; do
    download_model "$model" "$model_index"
    model_index=$((model_index + 1))
done

update_status "initializing" "models_complete" "All $TOTAL_MODELS models ready"

# Apply patches
update_status "initializing" "applying_patches" "Applying patches..."
PATCHES_APPLIED=0

if [ -f /patches/speaches-vad-params.sh ]; then
    log "Applying: speaches-vad-params.sh (streaming SegmentEvent/DoneEvent)"
    bash /patches/speaches-vad-params.sh
    PATCHES_APPLIED=1
fi

if [ -f /patches/speaches-diarization-progress.sh ]; then
    log "Applying: speaches-diarization-progress.sh (diarization phase progress)"
    bash /patches/speaches-diarization-progress.sh
    PATCHES_APPLIED=1
fi

if [ $PATCHES_APPLIED -eq 1 ]; then
    log "Patches applied, restarting server..."
    
    # Kill the temporary speaches server and tail
    kill $TAIL_PID 2>/dev/null || true
    kill $SERVER_PID 2>/dev/null || true
    
    # Wait with timeout
    for i in {1..10}; do
        if ! kill -0 $SERVER_PID 2>/dev/null; then
            break
        fi
        sleep 1
    done
    
    # Force kill if still running
    kill -9 $SERVER_PID 2>/dev/null || true
    
    # Mark as ready and update status BEFORE starting final server
    touch "$READY_FILE"
    update_status "ready" "complete" "Speaches ready (models downloaded, patches applied)" "$TOTAL_MODELS" ""
    log "=== Speaches Ready ==="
    
    # Stop status server (final speaches will handle health)
    if [ -n "$STATUS_SERVER_PID" ]; then
        kill $STATUS_SERVER_PID 2>/dev/null || true
    fi
    
    exec $SPEACHES_CMD
else
    touch "$READY_FILE"
    update_status "ready" "complete" "Speaches ready (no patches needed)" "$TOTAL_MODELS" ""
    log "=== Speaches Ready ==="
    
    # Stop status server
    if [ -n "$STATUS_SERVER_PID" ]; then
        kill $STATUS_SERVER_PID 2>/dev/null || true
    fi
    
    wait $SERVER_PID
fi
