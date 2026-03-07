#!/bin/bash
# Speaches startup script - TRACE VERSION
# Only applies trace patches to understand download flow

set -e

SPEACHES_PORT="${SPEACHES_PORT:-8000}"
WHISPER_MODEL="${WHISPER__MODEL:-Systran/faster-whisper-small}"
HF_CACHE="/home/ubuntu/.cache/huggingface/hub"
READY_FILE="/tmp/speaches-ready"
SPEACHES_LOG="/tmp/speaches.log"

SPEACHES_CMD="uvicorn --factory speaches.main:create_app --host 0.0.0.0 --port $SPEACHES_PORT"

rm -f "$READY_FILE"

DIARIZATION_MODELS=(
    "Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "fedirz/segmentation_community_1"
)

ALL_MODELS=("$WHISPER_MODEL" "${DIARIZATION_MODELS[@]}")
TOTAL_MODELS=${#ALL_MODELS[@]}

log() {
    echo "[startup] $(date '+%Y-%m-%d %H:%M:%S') $*"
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
    
    if check_model_cached "$model_id"; then
        log "[$index/$TOTAL_MODELS] Already cached: $model_id"
        return 0
    fi
    
    log "[$index/$TOTAL_MODELS] Downloading: $model_id"
    local start_time=$(date +%s)
    
    if curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model_id" > /dev/null 2>&1; then
        local duration=$(($(date +%s) - start_time))
        log "[$index/$TOTAL_MODELS] Downloaded: $model_id (${duration}s)"
        return 0
    else
        log "[$index/$TOTAL_MODELS] ERROR: Failed to download $model_id"
        return 1
    fi
}

# === Main ===

log "=== Speaches Startup (TRACE MODE) ==="
log "Whisper model: $WHISPER_MODEL"

# Apply ONLY the trace patch
log "--- Applying Trace Patch ---"
if [ -f /patches/speaches-download-trace.sh ]; then
    bash /patches/speaches-download-trace.sh
else
    log "WARNING: speaches-download-trace.sh not found!"
fi

log "--- Starting Server ---"

$SPEACHES_CMD 2>&1 | tee "$SPEACHES_LOG" &
SERVER_PID=$!

if ! wait_for_server; then
    log "Server failed to start"
    exit 1
fi

# Download just the first model for testing
log "--- Downloading First Model Only (for trace) ---"
download_model "$WHISPER_MODEL" "1"

log "--- Done ---"
touch "$READY_FILE"

wait $SERVER_PID
