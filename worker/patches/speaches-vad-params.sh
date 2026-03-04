#!/bin/bash
# Patch Speaches to:
# 1. Expose VAD parameters on the transcription endpoint (stt.py)
# 2. Add progress events to streaming transcription (whisper.py)
#
# This allows our worker to:
# - Pass VAD params to match settings
# - Receive progress events with segment_index/total_segments during streaming
#
# IMPORTANT: This patch is specific to speaches version 0.9.0-rc.3
# If upgrading speaches, verify the patch still applies correctly.
# Pinned version: ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1

set -e

STT_PY="/home/ubuntu/speaches/src/speaches/routers/stt.py"
WHISPER_PY="/home/ubuntu/speaches/src/speaches/executors/whisper.py"

# ============================================================================
# PATCH 1: stt.py - Expose VAD parameters
# ============================================================================

if grep -q "PATCHED_BY_WORKER" "$STT_PY" 2>/dev/null; then
    echo "[patch] stt.py already patched, skipping"
else
    echo "[patch] Patching $STT_PY to expose VAD parameters..."
    
    cp "$STT_PY" "${STT_PY}.bak"
    
    # Add form parameters after stream param
    sed -i '/stream: Annotated\[bool, Form()\] = False,/a\
    # PATCHED_BY_WORKER: Expose VAD options for progress tracking\
    vad_max_speech_duration_s: Annotated[float, Form(description="Max speech duration per segment")] = 30.0,\
    vad_min_silence_duration_ms: Annotated[int, Form(description="Min silence to split segments")] = 160,' "$STT_PY"
    
    # Replace VadRequest creation to use our params
    sed -i 's/vad_request = VadRequest(audio=audio, vad_options=DEFAULT_VAD_OPTIONS)/vad_request = VadRequest(audio=audio, vad_options=VadOptions(max_speech_duration_s=vad_max_speech_duration_s, min_silence_duration_ms=vad_min_silence_duration_ms))/' "$STT_PY"
    
    rm -rf /home/ubuntu/speaches/src/speaches/routers/__pycache__
    echo "[patch] stt.py patched!"
fi

# ============================================================================
# PATCH 2: whisper.py - Add progress events to streaming
# ============================================================================

if grep -q "PATCHED_PROGRESS_EVENT" "$WHISPER_PY" 2>/dev/null; then
    echo "[patch] whisper.py already patched, skipping"
else
    echo "[patch] Patching $WHISPER_PY to add progress events..."
    
    cp "$WHISPER_PY" "${WHISPER_PY}.bak"
    
    # The streaming handler currently has:
    #   for segment in segments:
    #       yield openai.types.audio.TranscriptionTextDeltaEvent(
    #           type="transcript.text.delta", delta=segment.text, logprobs=None
    #       )
    #
    # We need to:
    # 1. Add total_merged_segments = len(clip_timestamps) before the loop
    # 2. Add segment counter
    # 3. Yield a progress dict before each delta
    
    # First, add the counter initialization before the for loop
    # Find "for segment in segments:" and add lines before it
    sed -i '/^            for segment in segments:$/i\
            # PATCHED_PROGRESS_EVENT: Track progress through merged segments\
            total_merged_segments = len(clip_timestamps)\
            segment_idx = 0' "$WHISPER_PY"
    
    # Add json import after __future__ imports (must come after from __future__)
    if ! grep -q "^import json$" "$WHISPER_PY"; then
        # Insert after the last __future__ import line
        sed -i '/^from __future__ import/a import json' "$WHISPER_PY"
    fi
    
    # Now modify the for loop to increment counter and yield progress
    # We need to create a wrapper class for the progress event that has model_dump_json()
    # Simpler: use a NamedTuple-like approach with a custom class
    # Actually simplest: create the SSE string directly as a pseudo-event
    # 
    # The streaming response calls format_as_sse(x.model_dump_json())
    # So we need x.model_dump_json() to work. Create a simple wrapper.
    
    # Add a simple progress event class after imports
    sed -i '/^from speaches.executors.silero_vad_v5 import merge_segments/a\
\
# PATCHED_PROGRESS_EVENT: Simple class to emit progress in streaming\
class ProgressEvent:\
    def __init__(self, segment_index: int, total_segments: int, segment_end: float):\
        self.type = "transcript.progress"\
        self.segment_index = segment_index\
        self.total_segments = total_segments\
        self.segment_end = segment_end\
    def model_dump_json(self) -> str:\
        return json.dumps({"type": self.type, "segment_index": self.segment_index, "total_segments": self.total_segments, "segment_end": self.segment_end})' "$WHISPER_PY"
    
    # Replace the yield line to add progress before it
    sed -i 's/                yield openai.types.audio.TranscriptionTextDeltaEvent(/                segment_idx += 1\
                # Yield progress event before delta\
                yield ProgressEvent(segment_idx, total_merged_segments, segment.end)\
                yield openai.types.audio.TranscriptionTextDeltaEvent(/' "$WHISPER_PY"
    
    rm -rf /home/ubuntu/speaches/src/speaches/executors/__pycache__
    echo "[patch] whisper.py patched!"
fi

echo "[patch] All patches applied successfully!"
exit 0
