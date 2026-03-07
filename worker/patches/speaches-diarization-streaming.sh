#!/bin/bash
# Patch speaches to add streaming progress to /v1/audio/diarization endpoint
#
# This patch:
# 1. Modifies the pipeline to yield progress events instead of just logging
# 2. Adds a streaming response option to the diarization endpoint
# 3. Emits SSE events: diarization.phase (progress) and diarization.done (final result)
#
# Progress events:
# {
#   "type": "diarization.phase",
#   "phase": "segmentation|embedding|clustering|reconstruction",
#   "status": "start|complete",
#   "percent": 0-100,
#   "duration_s": 0.444  (only on complete)
# }
#
# Done event:
# {
#   "type": "diarization.done",
#   "duration": 60.0,
#   "segments": [...]
# }

set -e

echo "[patch] Adding streaming progress to diarization endpoint..."

SPEACHES_SRC="/home/ubuntu/speaches/src/speaches"
ONNX_DIAR="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/onnx_diarization"

# 1. Patch the pipeline to yield events instead of just logging
echo "[patch] Patching onnx_diarization/pipeline.py..."

python3 - "$ONNX_DIAR/pipeline.py" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Check if already patched for streaming
if "PATCHED_STREAMING_PROGRESS" in content:
    print("[patch] pipeline.py already patched for streaming")
    sys.exit(0)

# Replace the _emit_phase_progress function to also store events
old_emit = '''# PATCHED_DIARIZATION_PROGRESS: Helper to emit structured phase progress
def _emit_phase_progress(phase: str, status: str, **kwargs) -> None:
    """Emit structured JSON log for diarization phase progress."""
    payload = {"diarization_progress": True, "phase": phase, "status": status, **kwargs}
    logger.info(json.dumps(payload))'''

new_emit = '''# PATCHED_STREAMING_PROGRESS: Helper to emit and store phase progress events
_progress_events = []  # Module-level storage for progress events

def _emit_phase_progress(phase: str, status: str, **kwargs) -> None:
    """Emit structured JSON log for diarization phase progress."""
    payload = {"diarization_progress": True, "phase": phase, "status": status, **kwargs}
    logger.info(json.dumps(payload))
    # Store event for streaming retrieval
    _progress_events.append(payload)

def get_progress_events() -> list:
    """Get and clear accumulated progress events."""
    global _progress_events
    events = _progress_events.copy()
    _progress_events = []
    return events

def clear_progress_events() -> None:
    """Clear accumulated progress events."""
    global _progress_events
    _progress_events = []'''

content = content.replace(old_emit, new_emit)

with open(file_path, "w") as f:
    f.write(content)

print("[patch] pipeline.py patched for streaming progress")
PYPATCH

# 2. Patch the diarization router to support streaming
echo "[patch] Patching routers/diarization.py..."

python3 - "$SPEACHES_SRC/routers/diarization.py" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Check if already patched
if "stream: Annotated" in content:
    print("[patch] diarization.py already patched for streaming")
    sys.exit(0)

# Add imports for streaming
old_imports = '''from fastapi import (
    APIRouter,
    Form,
    Response,
)
from fastapi.responses import JSONResponse'''

new_imports = '''from fastapi import (
    APIRouter,
    Form,
    Response,
)
from fastapi.responses import JSONResponse, StreamingResponse'''

content = content.replace(old_imports, new_imports)

# Add import for pipeline progress functions
old_pipeline_import = '''from onnx_diarization.pipeline import PyannnoteSegmentation, SpeakerDiarizationPipeline'''
new_pipeline_import = '''from onnx_diarization.pipeline import PyannnoteSegmentation, SpeakerDiarizationPipeline, get_progress_events, clear_progress_events'''

content = content.replace(old_pipeline_import, new_pipeline_import)

# Add stream parameter to endpoint
old_signature = '''def diarize_audio(
    executor_registry: ExecutorRegistryDependency,
    audio: AudioFileDependency,
    known_speaker_names: Annotated[list[str] | None, Form(alias="known_speaker_names[]")] = None,
    known_speaker_references: Annotated[list[str] | None, Form(alias="known_speaker_references[]")] = None,
    response_format: Annotated[Literal["json", "rttm"] | None, Form()] = "json",
) -> Response:'''

new_signature = '''def diarize_audio(
    executor_registry: ExecutorRegistryDependency,
    audio: AudioFileDependency,
    known_speaker_names: Annotated[list[str] | None, Form(alias="known_speaker_names[]")] = None,
    known_speaker_references: Annotated[list[str] | None, Form(alias="known_speaker_references[]")] = None,
    response_format: Annotated[Literal["json", "rttm"] | None, Form()] = "json",
    stream: Annotated[bool, Form()] = False,
) -> Response:'''

content = content.replace(old_signature, new_signature)

# Add streaming logic before the pipeline call
# Find the pipeline call and wrap it
old_pipeline_section = '''        diarization_results = pipeline(
            audio.data,
            file_id=audio.name,
            known_speakers=known_speakers_dict,
        )'''

new_pipeline_section = '''        # Clear any previous progress events
        clear_progress_events()
        
        diarization_results = pipeline(
            audio.data,
            file_id=audio.name,
            known_speakers=known_speakers_dict,
        )
        
        # If streaming, return SSE response
        if stream:
            return _create_streaming_response(audio, diarization_results)'''

content = content.replace(old_pipeline_section, new_pipeline_section)

# Add the streaming response helper function before the endpoint
streaming_helper = '''
import json as json_module
import time

# Phase weights for progress calculation (based on typical timing)
PHASE_WEIGHTS = {
    "segmentation": 10,   # ~10% of time
    "embedding": 80,      # ~80% of time (most expensive)
    "clustering": 5,      # ~5% of time
    "reconstruction": 5,  # ~5% of time
}

def _calculate_phase_percent(phase: str, status: str) -> int:
    """Calculate overall progress percentage based on phase."""
    phases = ["segmentation", "embedding", "clustering", "reconstruction"]
    
    if phase not in phases:
        return 0
    
    phase_idx = phases.index(phase)
    
    # Sum weights of completed phases
    completed_weight = sum(PHASE_WEIGHTS.get(p, 0) for p in phases[:phase_idx])
    
    if status == "start":
        return completed_weight
    else:  # complete
        return completed_weight + PHASE_WEIGHTS.get(phase, 0)


def _create_streaming_response(audio, diarization_results) -> StreamingResponse:
    """Create SSE streaming response with progress events."""
    
    def generate_events():
        # Get accumulated progress events
        progress_events = get_progress_events()
        
        # Emit progress events
        for event in progress_events:
            phase = event.get("phase", "")
            status = event.get("status", "")
            percent = _calculate_phase_percent(phase, status)
            
            sse_event = {
                "type": "diarization.phase",
                "phase": phase,
                "status": status,
                "percent": percent,
            }
            if "duration_s" in event:
                sse_event["duration_s"] = event["duration_s"]
            if "num_chunks" in event:
                sse_event["num_chunks"] = event["num_chunks"]
            
            yield f"data: {json_module.dumps(sse_event)}\\n\\n"
        
        # Build final segments
        segments = []
        for segment in diarization_results.itersegments():
            labels = diarization_results.get_labels(segment)
            if len(labels) == 0:
                speaker = "UNKNOWN"
            else:
                speaker = next(iter(labels))
            segments.append({
                "start": segment.start,
                "end": segment.end,
                "speaker": speaker,
            })
        
        # Emit done event with results
        done_event = {
            "type": "diarization.done",
            "duration": float(audio.duration),
            "segments": segments,
        }
        yield f"data: {json_module.dumps(done_event)}\\n\\n"
    
    return StreamingResponse(
        generate_events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


'''

# Insert helper before the router definition
router_line = 'router = APIRouter()'
content = content.replace(router_line, streaming_helper + router_line)

with open(file_path, "w") as f:
    f.write(content)

print("[patch] diarization.py patched for streaming")
PYPATCH

echo "[patch] Diarization streaming patch complete!"
echo "[patch] Endpoint now supports: POST /v1/audio/diarization?stream=true"
