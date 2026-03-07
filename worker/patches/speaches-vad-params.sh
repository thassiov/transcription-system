#!/bin/bash
# Patch Speaches to:
# 1. Expose VAD parameters on the transcription endpoint (stt.py)
# 2. Add full segment events to streaming transcription (whisper.py)
#
# This allows our worker to:
# - Pass VAD params to match settings
# - Receive full segment data (with timestamps and words) during streaming
# - Eliminate the need for a second sync call after streaming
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
# PATCH 2: whisper.py - Full segment events in streaming (replaces text.delta)
# ============================================================================

if grep -q "PATCHED_SEGMENT_EVENT" "$WHISPER_PY" 2>/dev/null; then
    echo "[patch] whisper.py already patched, skipping"
else
    echo "[patch] Patching $WHISPER_PY to emit full segment events..."
    
    cp "$WHISPER_PY" "${WHISPER_PY}.bak"
    
    # Use Python for precise patching
    python3 << 'PYTHON_PATCH'
import re

whisper_py = "/home/ubuntu/speaches/src/speaches/executors/whisper.py"

with open(whisper_py, 'r') as f:
    content = f.read()

# 1. Add json import after __future__ imports
if 'import json' not in content:
    content = content.replace(
        'from __future__ import annotations',
        'from __future__ import annotations\nimport json'
    )

# 2. Add SegmentEvent and DoneEvent classes after silero_vad import
event_classes = '''

# PATCHED_SEGMENT_EVENT: Classes to emit full segment data in streaming
class SegmentEvent:
    """Emits full segment with timestamps and words during streaming."""
    def __init__(self, index: int, total: int, segment):
        self.type = "transcript.segment"
        self.index = index
        self.total = total
        self.segment = segment
    def model_dump_json(self) -> str:
        words = []
        if self.segment.words:
            words = [{"word": w.word, "start": w.start, "end": w.end} for w in self.segment.words]
        return json.dumps({
            "type": self.type,
            "index": self.index,
            "total": self.total,
            "segment": {
                "id": self.segment.id,
                "start": self.segment.start,
                "end": self.segment.end,
                "text": self.segment.text,
                "words": words
            }
        })

class DoneEvent:
    """Emits final metadata when streaming completes."""
    def __init__(self, text: str, language: str, duration: float):
        self.type = "transcript.done"
        self.text = text
        self.language = language
        self.duration = duration
    def model_dump_json(self) -> str:
        return json.dumps({
            "type": self.type,
            "text": self.text,
            "language": self.language,
            "duration": self.duration
        })
'''

content = content.replace(
    'from speaches.executors.silero_vad_v5 import merge_segments',
    'from speaches.executors.silero_vad_v5 import merge_segments' + event_classes
)

# 3. In handle_streaming_transcription_request, change _transcription_info to transcription_info
# Only in the streaming function (there's only one occurrence with underscore)
content = content.replace(
    'segments, _transcription_info = whisper_model.transcribe(',
    'segments, transcription_info = whisper_model.transcribe('
)

# 4. Replace the streaming for-loop and yields
# Find the streaming function and replace the relevant section
old_streaming_loop = '''            for segment in segments:
                yield openai.types.audio.TranscriptionTextDeltaEvent(
                    type="transcript.text.delta", delta=segment.text, logprobs=None
                )

            yield openai.types.audio.TranscriptionTextDoneEvent(
                type="transcript.text.done", text="".join(segment.text for segment in segments), logprobs=None
            )'''

new_streaming_loop = '''            # PATCHED_SEGMENT_EVENT: Track segments for streaming
            total_segments = len(clip_timestamps)
            segment_idx = 0
            all_segments = []
            for segment in segments:
                segment_idx += 1
                all_segments.append(segment)
                yield SegmentEvent(segment_idx, total_segments, segment)

            yield DoneEvent(
                text="".join(seg.text for seg in all_segments),
                language=transcription_info.language,
                duration=transcription_info.duration
            )'''

content = content.replace(old_streaming_loop, new_streaming_loop)

with open(whisper_py, 'w') as f:
    f.write(content)

print("[patch] Python patch applied successfully")
PYTHON_PATCH
    
    rm -rf /home/ubuntu/speaches/src/speaches/executors/__pycache__
    echo "[patch] whisper.py patched!"
fi

echo "[patch] All patches applied successfully!"
exit 0
