#!/bin/bash
# Speaches startup script - downloads required models and starts server
#
# This script:
# 1. Downloads required models (whisper, wespeaker, segmentation) if not cached
# 2. Applies streaming patches (SegmentEvent/DoneEvent)
# 3. Starts the speaches server
#
# Models are cached in /home/ubuntu/.cache/huggingface/hub (Docker volume)
# and persist across restarts.

set -e

SPEACHES_PORT="${SPEACHES_PORT:-8000}"
WHISPER_MODEL="${WHISPER__MODEL:-Systran/faster-whisper-small}"
HF_CACHE="/home/ubuntu/.cache/huggingface/hub"

# Models required for diarization (hardcoded in speaches source)
DIARIZATION_MODELS=(
    "Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "fedirz/segmentation_community_1"
)

log() {
    echo "[speaches-startup] $(date '+%Y-%m-%d %H:%M:%S') $*"
}

check_model_cached() {
    local model_id="$1"
    local cache_dir="$HF_CACHE/models--${model_id//\//--.}"
    [ -d "$cache_dir" ]
}

download_model() {
    local model_id="$1"
    local start_time=$(date +%s)
    
    if check_model_cached "$model_id"; then
        log "Model already cached: $model_id"
        return 0
    fi
    
    log "Downloading model: $model_id (this may take a few minutes)..."
    
    # Trigger download via API - this blocks until complete
    local response
    response=$(curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model_id" 2>&1) || {
        log "WARNING: Download request failed for $model_id, may already be downloading"
    }
    
    # Wait for model to appear in cache (download happens async in speaches)
    local waited=0
    while ! check_model_cached "$model_id" && [ $waited -lt 300 ]; do
        sleep 5
        waited=$((waited + 5))
        log "Waiting for $model_id... (${waited}s)"
    done
    
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    
    if check_model_cached "$model_id"; then
        log "Model downloaded: $model_id (${duration}s)"
    else
        log "WARNING: Model may not have downloaded: $model_id"
    fi
}

log "=== Speaches Startup ==="
log "Whisper model: $WHISPER_MODEL"
log "Diarization models: ${DIARIZATION_MODELS[*]}"
log "Cache directory: $HF_CACHE"

# Check what's already cached
log "Checking cached models..."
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
log "Starting speaches server..."
speaches 2>&1 &
SERVER_PID=$!

# Wait for server to be ready
log "Waiting for server to be ready..."
for i in {1..60}; do
    if curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
        log "Server ready after ${i}s"
        break
    fi
    if ! kill -0 $SERVER_PID 2>/dev/null; then
        log "ERROR: Server process died"
        exit 1
    fi
    sleep 1
done

if ! curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
    log "ERROR: Server failed to start within 60s"
    exit 1
fi

# Download models
log "--- Model Downloads ---"
download_model "$WHISPER_MODEL"
for model in "${DIARIZATION_MODELS[@]}"; do
    download_model "$model"
done
log "--- Model Downloads Complete ---"

# Apply patches
log "--- Applying Patches ---"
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
    kill $SERVER_PID
    wait $SERVER_PID 2>/dev/null || true
    log "=== Speaches Ready ==="
    exec speaches
else
    log "No patches found, running unpatched"
    log "=== Speaches Ready ==="
    wait $SERVER_PID
fi
