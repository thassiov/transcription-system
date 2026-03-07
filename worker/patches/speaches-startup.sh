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

# Models required for diarization (hardcoded in speaches source)
DIARIZATION_MODELS=(
    "Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "fedirz/segmentation_community_1"
)

echo "=== Speaches Startup ==="
echo "Whisper model: $WHISPER_MODEL"
echo "Port: $SPEACHES_PORT"

# Start speaches in background for model downloads
echo "Starting speaches server for model downloads..."
speaches &
SERVER_PID=$!

# Wait for server to be ready
echo "Waiting for server to be ready..."
for i in {1..60}; do
    if curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
        echo "Server ready after ${i}s"
        break
    fi
    if ! kill -0 $SERVER_PID 2>/dev/null; then
        echo "ERROR: Server process died"
        exit 1
    fi
    sleep 1
done

if ! curl -sf http://localhost:$SPEACHES_PORT/health > /dev/null 2>&1; then
    echo "ERROR: Server failed to start within 60s"
    exit 1
fi

# Download whisper model
echo "Ensuring whisper model is downloaded: $WHISPER_MODEL"
curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$WHISPER_MODEL" || {
    echo "Whisper model download triggered"
}

# Download diarization models
for model in "${DIARIZATION_MODELS[@]}"; do
    echo "Ensuring diarization model is downloaded: $model"
    curl -sf -X POST "http://localhost:$SPEACHES_PORT/v1/models/$model" || {
        echo "Model download triggered: $model"
    }
done

# Apply patches
PATCHES_APPLIED=0

if [ -f /patches/speaches-vad-params.sh ]; then
    echo "Applying streaming patches (VAD params, SegmentEvent/DoneEvent)..."
    bash /patches/speaches-vad-params.sh
    PATCHES_APPLIED=1
fi

if [ -f /patches/speaches-diarization-progress.sh ]; then
    echo "Applying diarization progress patches..."
    bash /patches/speaches-diarization-progress.sh
    PATCHES_APPLIED=1
fi

if [ $PATCHES_APPLIED -eq 1 ]; then
    echo "Patches applied, restarting server..."
    kill $SERVER_PID
    wait $SERVER_PID 2>/dev/null || true
    exec speaches
else
    echo "No patches found, running unpatched"
    wait $SERVER_PID
fi
