#!/bin/bash
# Speaches startup script - downloads required models and starts server
#
# This script:
# 1. Applies patches (download status endpoint, streaming events, diarization progress)
# 2. Starts speaches server
# 3. Downloads required models via API (progress available at /v1/downloads/status)
# 4. Creates /tmp/speaches-ready marker file
#
# Models are cached in /home/ubuntu/.cache/huggingface/hub (Docker volume)
# and persist across restarts.
#
# Status API (on main speaches port):
#   GET /v1/downloads/status -> {"is_downloading": true, "current_model": "...", "progress": {...}}
#   GET /health -> {"message": "OK"}
#
# Healthcheck: Container is "healthy" when /tmp/speaches-ready exists AND /health responds.

set -e

SPEACHES_PORT="${SPEACHES_PORT:-8000}"
WHISPER_MODEL="${WHISPER__MODEL:-Systran/faster-whisper-small}"
HF_CACHE="/home/ubuntu/.cache/huggingface/hub"
READY_FILE="/tmp/speaches-ready"
SPEACHES_LOG="/tmp/speaches.log"

# Speaches server command
SPEACHES_CMD="uvicorn --factory speaches.main:create_app --host 0.0.0.0 --port $SPEACHES_PORT"

# Remove ready file on startup (in case of restart)
rm -f "$READY_FILE"

# Models required for diarization (hardcoded in speaches source)
DIARIZATION_MODELS=(
    "Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "fedirz/segmentation_community_1"
)

ALL_MODELS=("$WHISPER_MODEL" "${DIARIZATION_MODELS[@]}")
TOTAL_MODELS=${#ALL_MODELS[@]}

log() {
    echo "[speaches-startup] $(date '+%Y-%m-%d %H:%M:%S') $*"
}

check_model_cached() {
    local model_id="$1"
    local cache_dir="$HF_CACHE/models--${model_id//\//--}"
    [ -d "$cache_dir" ]
}

wait_for_server() {
    log "Waiting for speaches server..."
    for i in {1..60}; do
        if curl -sf "http://localhost:$SPEACHES_PORT/health" > /dev/null 2>&1; then
            log "Server ready after ${i}s"
            return 0
        fi
        sleep 1
    done
    log "ERROR: Server failed to start within 60s"
    return 1
}

download_model() {
    local model_id="$1"
    local index="$2"
    local cached=""
    
    if check_model_cached "$model_id"; then
        cached=" (cached)"
    fi
    
    log "[$index/$TOTAL_MODELS] Loading: $model_id$cached"
    
    # Always call API - this triggers tracker and handles both cached/fresh models
    # Progress available at /v1/downloads/status while this runs
    local start_time=$(date +%s)
    
    if curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model_id" > /dev/null 2>&1; then
        local duration=$(($(date +%s) - start_time))
        log "[$index/$TOTAL_MODELS] Ready: $model_id (${duration}s)"
        return 0
    else
        log "[$index/$TOTAL_MODELS] ERROR: Failed to load $model_id"
        return 1
    fi
}

# === Main ===

log "=== Speaches Startup ==="
log "Whisper model: $WHISPER_MODEL"
log "Diarization models: ${DIARIZATION_MODELS[*]}"
log "Total models: $TOTAL_MODELS"

# Check cached models
cached_count=0
if [ -d "$HF_CACHE" ]; then
    cached_count=$(ls -1 "$HF_CACHE" 2>/dev/null | grep -c "^models--" || echo 0)
fi
log "Cached models: $cached_count"

# Apply patches before starting server
log "--- Applying Patches ---"

if [ -f /patches/speaches-download-status.sh ]; then
    log "Applying: download status endpoint"
    bash /patches/speaches-download-status.sh
fi

if [ -f /patches/speaches-vad-params.sh ]; then
    log "Applying: streaming SegmentEvent/DoneEvent"
    bash /patches/speaches-vad-params.sh
fi

if [ -f /patches/speaches-diarization-progress.sh ]; then
    log "Applying: diarization phase progress"
    bash /patches/speaches-diarization-progress.sh
fi

if [ -f /patches/speaches-diarization-streaming.sh ]; then
    log "Applying: diarization streaming progress"
    bash /patches/speaches-diarization-streaming.sh
fi

log "--- Starting Server ---"

# Start speaches (output to log and stdout)
$SPEACHES_CMD 2>&1 | tee "$SPEACHES_LOG" &
SERVER_PID=$!

# Wait for server to be ready
if ! wait_for_server; then
    log "Server failed to start"
    exit 1
fi

# Download models
log "--- Downloading Models ---"

# Initialize download tracker with total model count
curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/downloads/init" \
    -H "Content-Type: application/json" \
    -d "{\"models_total\": $TOTAL_MODELS}" > /dev/null 2>&1 || true

model_index=1
download_failed=0

for model in "${ALL_MODELS[@]}"; do
    if ! download_model "$model" "$model_index"; then
        download_failed=1
    fi
    model_index=$((model_index + 1))
done

if [ $download_failed -eq 1 ]; then
    log "ERROR: Some models failed to download"
    exit 1
fi

log "--- All Models Ready ---"

# Mark as ready
touch "$READY_FILE"
log "=== Speaches Ready ==="

# Wait for server (keep container running)
wait $SERVER_PID
