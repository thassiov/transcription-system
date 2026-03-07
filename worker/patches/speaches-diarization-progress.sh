#!/bin/bash
# Patch Speaches to add phase-based progress logging for diarization
#
# This patch adds structured INFO log messages at each diarization phase,
# allowing external monitoring to track progress through the pipeline:
#
#   {"phase": "segmentation", "status": "start"}
#   {"phase": "segmentation", "status": "complete"}
#   {"phase": "embedding", "status": "start", "num_segments": 171}
#   {"phase": "embedding", "status": "complete"}
#   {"phase": "clustering", "status": "start"}
#   {"phase": "clustering", "status": "complete", "num_speakers": 3}
#   {"phase": "reconstruction", "status": "start"}
#   {"phase": "reconstruction", "status": "complete"}
#
# NOTE: This is a lightweight progress solution. For granular per-batch
# progress during embedding extraction, see docs/diarization-streaming-progress-plan.md
#
# IMPORTANT: This patch is specific to onnx_diarization version installed with speaches.
# Pinned version: ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1

set -e

PIPELINE_PY="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/onnx_diarization/pipeline.py"

# ============================================================================
# PATCH: pipeline.py - Add phase progress logging
# ============================================================================

if grep -q "PATCHED_DIARIZATION_PROGRESS" "$PIPELINE_PY" 2>/dev/null; then
    echo "[patch] pipeline.py already patched for diarization progress, skipping"
else
    echo "[patch] Patching $PIPELINE_PY to add diarization phase progress..."
    
    cp "$PIPELINE_PY" "${PIPELINE_PY}.bak"
    
    # Add json import after existing imports (if not already present)
    if ! grep -q "^import json$" "$PIPELINE_PY"; then
        sed -i '/^import logging$/a import json' "$PIPELINE_PY"
    fi
    
    # Add a helper function after the logger definition
    # Find "logger = logging.getLogger(__name__)" and add helper after it
    sed -i '/^logger = logging.getLogger(__name__)$/a\
\
# PATCHED_DIARIZATION_PROGRESS: Helper to emit structured phase progress\
def _emit_phase_progress(phase: str, status: str, **kwargs) -> None:\
    """Emit structured JSON log for diarization phase progress."""\
    payload = {"diarization_progress": True, "phase": phase, "status": status, **kwargs}\
    logger.info(json.dumps(payload))' "$PIPELINE_PY"
    
    # Now patch the __call__ method to emit progress at each phase
    # We need to add progress calls around each major operation
    
    # 1. Before segmentation: emit segmentation start
    sed -i '/t_seg_start = time.perf_counter()$/a\
        _emit_phase_progress("segmentation", "start")' "$PIPELINE_PY"
    
    # 2. After segmentation: emit segmentation complete
    sed -i '/t_seg = time.perf_counter() - t_seg_start$/a\
        _emit_phase_progress("segmentation", "complete", duration_s=round(t_seg, 3))' "$PIPELINE_PY"
    
    # 3. Before embedding: emit embedding start (with segment count for context)
    sed -i '/t_embed_start = time.perf_counter()$/a\
        _emit_phase_progress("embedding", "start", num_chunks=segmentations.data.shape[0])' "$PIPELINE_PY"
    
    # 4. After embedding: emit embedding complete
    sed -i '/t_embed = time.perf_counter() - t_embed_start$/a\
        _emit_phase_progress("embedding", "complete", duration_s=round(t_embed, 3))' "$PIPELINE_PY"
    
    # 5. Before clustering: emit clustering start
    sed -i '/t_cluster_start = time.perf_counter()$/a\
        _emit_phase_progress("clustering", "start")' "$PIPELINE_PY"
    
    # 6. After clustering: emit clustering complete (with speaker count)
    sed -i '/t_cluster = time.perf_counter() - t_cluster_start$/a\
        _emit_phase_progress("clustering", "complete", duration_s=round(t_cluster, 3))' "$PIPELINE_PY"
    
    # 7. Before reconstruction: emit reconstruction start
    sed -i '/t_reconstruct_start = time.perf_counter()$/a\
        _emit_phase_progress("reconstruction", "start")' "$PIPELINE_PY"
    
    # 8. After reconstruction: emit reconstruction complete
    sed -i '/t_reconstruct = time.perf_counter() - t_reconstruct_start$/a\
        _emit_phase_progress("reconstruction", "complete", duration_s=round(t_reconstruct, 3))' "$PIPELINE_PY"
    
    # Clear pycache to ensure patch takes effect
    rm -rf /home/ubuntu/speaches/.venv/lib/python3.12/site-packages/onnx_diarization/__pycache__
    
    echo "[patch] pipeline.py patched for diarization progress!"
fi

echo "[patch] Diarization progress patch applied successfully!"
exit 0
