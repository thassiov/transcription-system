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
    
    cat > "$STATUS_FILE" << EOF
{
  "status": "$status",
  "step": "$step",
  "message": "$message",
  "models": {
    "total": $TOTAL_MODELS,
    "completed": $model_index,
    "current": "$model_name"
  }
}
EOF
    log "$message"
}

check_model_cached() {
    local model_id="$1"
    local cache_dir="$HF_CACHE/models--${model_id//\//--.}"
    [ -d "$cache_dir" ]
}

download_model() {
    local model_id="$1"
    local model_index="$2"
    local start_time=$(date +%s)
    
    if check_model_cached "$model_id"; then
        update_status "initializing" "model_cached" "Model already cached: $model_id" "$model_index" "$model_id"
        return 0
    fi
    
    update_status "initializing" "downloading" "Downloading model: $model_id (this may take a few minutes)..." "$((model_index - 1))" "$model_id"
    
    # Trigger download via API - this blocks until complete
    local response
    response=$(curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model_id" 2>&1) || {
        log "WARNING: Download request failed for $model_id, may already be downloading"
    }
    
    # Wait for model to appear in cache (download happens async in speaches)
    local waited=0
    while ! check_model_cached "$model_id" && [ $waited -lt 1800 ]; do
        sleep 5
        waited=$((waited + 5))
        update_status "initializing" "downloading" "Downloading $model_id... (${waited}s elapsed)" "$((model_index - 1))" "$model_id"
    done
    
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    
    if check_model_cached "$model_id"; then
        update_status "initializing" "model_complete" "Model downloaded: $model_id (${duration}s)" "$model_index" "$model_id"
    else
        update_status "initializing" "model_warning" "WARNING: Model may not have downloaded: $model_id" "$model_index" "$model_id"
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
update_status "initializing" "starting_server" "Starting speaches server..."
speaches 2>&1 &
SERVER_PID=$!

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

# Stop status server (speaches will take over on port 8000)
if [ -n "$STATUS_SERVER_PID" ]; then
    kill $STATUS_SERVER_PID 2>/dev/null || true
fi

if [ $PATCHES_APPLIED -eq 1 ]; then
    log "Patches applied, restarting server..."
    kill $SERVER_PID
    wait $SERVER_PID 2>/dev/null || true
    
    # Mark as ready and update status BEFORE starting final server
    touch "$READY_FILE"
    update_status "ready" "complete" "Speaches ready (models downloaded, patches applied)" "$TOTAL_MODELS" ""
    log "=== Speaches Ready ==="
    exec speaches
else
    touch "$READY_FILE"
    update_status "ready" "complete" "Speaches ready (no patches needed)" "$TOTAL_MODELS" ""
    log "=== Speaches Ready ==="
    wait $SERVER_PID
fi
