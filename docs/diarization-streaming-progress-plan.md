# Diarization Streaming Progress - Future Implementation Plan

> **Status**: Not implemented. Using phase-based progress (Option C) for now.
> **Created**: 2026-03-06
> **Context**: This plan was developed during progress reporting improvements but deferred due to complexity.

## Overview

Add streaming progress support to the Speaches diarization endpoint, similar to how transcription streaming works with `transcript.progress` events.

## Current State

Diarization is synchronous - the worker calls `/v1/audio/diarization`, waits for completion, then gets the result. No progress updates during processing.

## Proposed Solution: Streaming Diarization Endpoint

### How it would work

```
POST /v1/audio/diarization?stream=true
  → SSE: {"type": "diarization.progress", "phase": "segmentation", "percent": 0}
  → SSE: {"type": "diarization.progress", "phase": "segmentation", "percent": 100}
  → SSE: {"type": "diarization.progress", "phase": "embedding", "percent": 0}
  → SSE: {"type": "diarization.progress", "phase": "embedding", "percent": 25, "batch": 1, "total_batches": 4}
  → SSE: {"type": "diarization.progress", "phase": "embedding", "percent": 50, "batch": 2, "total_batches": 4}
  → SSE: {"type": "diarization.progress", "phase": "embedding", "percent": 75, "batch": 3, "total_batches": 4}
  → SSE: {"type": "diarization.progress", "phase": "embedding", "percent": 100, "batch": 4, "total_batches": 4}
  → SSE: {"type": "diarization.progress", "phase": "clustering", "percent": 100}
  → SSE: {"type": "diarization.done", "segments": [...], "duration": 10.5}
```

### Pipeline Timing Breakdown

From actual logs, diarization phases take approximately:
- **Segmentation**: ~5% of total time
- **Embedding extraction**: ~95% of total time (this is the bottleneck)
- **Clustering**: <1%
- **Reconstruction**: <1%

The embedding extraction processes in batches, so we can report per-batch progress for smooth updates.

## Files to Patch

### 1. `speaches/routers/diarization.py`

Add `stream` parameter and SSE response generator:

```python
# Add to imports
import json
from fastapi.responses import StreamingResponse

@router.post("/v1/audio/diarization")
def diarize_audio(
    executor_registry: ExecutorRegistryDependency,
    audio: AudioFileDependency,
    known_speaker_names: Annotated[list[str] | None, Form(alias="known_speaker_names[]")] = None,
    known_speaker_references: Annotated[list[str] | None, Form(alias="known_speaker_references[]")] = None,
    response_format: Annotated[Literal["json", "rttm"] | None, Form()] = "json",
    stream: Annotated[bool, Form()] = False,  # NEW PARAMETER
) -> Response:
    # ... existing setup code ...
    
    if stream:
        def generate():
            progress_events = []
            
            def on_progress(phase: str, percent: int, **kwargs):
                event = {"type": "diarization.progress", "phase": phase, "percent": percent, **kwargs}
                yield f"data: {json.dumps(event)}\n\n"
            
            # Run pipeline with progress callback
            diarization_results = pipeline(
                audio.data,
                file_id=audio.name,
                known_speakers=known_speakers_dict,
                progress_callback=on_progress,  # NEW
            )
            
            # Build final response
            segments = []
            for segment in diarization_results.itersegments():
                labels = diarization_results.get_labels(segment)
                speaker = next(iter(labels)) if labels else "UNKNOWN"
                segments.append({
                    "start": segment.start,
                    "end": segment.end,
                    "speaker": speaker,
                })
            
            # Emit final result
            final_event = {
                "type": "diarization.done",
                "duration": float(audio.duration),
                "segments": segments,
            }
            yield f"data: {json.dumps(final_event)}\n\n"
        
        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    else:
        # ... existing sync code ...
```

### 2. `onnx_diarization/pipeline.py`

Add `progress_callback` parameter to `__call__()`:

```python
from typing import Callable

ProgressCallback = Callable[[str, int], None]  # (phase, percent) -> None

class SpeakerDiarizationPipeline:
    def __call__(
        self,
        waveform: npt.NDArray[np.float32],
        file_id: str | None = None,
        known_speakers: dict[str, npt.NDArray[np.float32]] | None = None,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
        progress_callback: ProgressCallback | None = None,  # NEW
    ) -> Annotation:
        
        # Helper to emit progress
        def emit(phase: str, percent: int, **kwargs):
            if progress_callback:
                progress_callback(phase, percent, **kwargs)
        
        emit("segmentation", 0)
        segmentations = self.segmentation(waveform)
        emit("segmentation", 100)
        
        # ... speaker count check ...
        
        emit("embedding", 0)
        embeddings = self._get_embeddings(
            waveform, 
            segmentations,
            progress_callback=lambda p, **kw: emit("embedding", p, **kw),  # Forward
        )
        emit("embedding", 100)
        
        emit("clustering", 0)
        hard_clusters, _soft_clusters, centroids = self.clustering(...)
        emit("clustering", 100)
        
        emit("reconstruction", 0)
        # ... reconstruction code ...
        emit("reconstruction", 100)
        
        return annotation
```

### 3. `onnx_diarization/embedding.py`

Add `progress_callback` to `extract()` and `_run_batched_inference()`:

```python
def extract(
    self,
    fbank_data: FbankData,
    segments: list[EmbeddingSegment] | None = None,
    batch_size: int = DEFAULT_EMBEDDING_BATCH_SIZE,
    progress_callback: Callable[[int], None] | None = None,  # NEW: receives percent
) -> npt.NDArray[np.float32]:
    # ... existing code ...
    
    embeddings = self._run_batched_inference(
        masked_items, 
        len(segments), 
        fbank_segments.shape[2], 
        inference_batch_size=batch_size,
        progress_callback=progress_callback,  # Forward
    )
    return embeddings

def _run_batched_inference(
    self,
    masked_items: list[npt.NDArray[np.float32] | None],
    batch_size: int,
    feature_dim: int,
    inference_batch_size: int,
    progress_callback: Callable[[int], None] | None = None,  # NEW
) -> npt.NDArray[np.float32]:
    # ... existing setup ...
    
    total_batches = (len(sorted_indices) + inference_batch_size - 1) // inference_batch_size
    
    for batch_idx, batch_start in enumerate(range(0, len(sorted_indices), inference_batch_size)):
        # ... process batch ...
        
        # Report progress after each batch
        if progress_callback:
            percent = int(((batch_idx + 1) / total_batches) * 100)
            progress_callback(percent, batch=batch_idx + 1, total_batches=total_batches)
    
    return embeddings_output
```

## Worker Changes

### Add `diarize_streaming()` to `speaches_client.py`

```python
async def diarize_streaming(
    self,
    audio_path: Path,
    progress_callback: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Diarize with streaming progress updates.
    
    Args:
        audio_path: Path to audio file
        progress_callback: Called with (percent, phase, **kwargs) for progress updates
    
    Returns:
        List of speaker segments
    """
    url = f"{self.base_url}/v1/audio/diarization"
    log = logger.bind(audio_path=str(audio_path))
    
    log.info("Starting streaming diarization")
    
    try:
        client = await self._get_client()
        
        with open(audio_path, "rb") as f:
            file_content = f.read()
        
        files = {"file": (audio_path.name, file_content, "audio/wav")}
        data = {"response_format": "json", "stream": "true"}
        
        async with client.stream("POST", url, files=files, data=data) as response:
            response.raise_for_status()
            
            async for line in response.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                
                try:
                    event = json.loads(line[6:])
                    event_type = event.get("type", "")
                    
                    if event_type == "diarization.progress":
                        phase = event.get("phase", "")
                        percent = event.get("percent", 0)
                        
                        # Map phase progress to overall diarization progress
                        # segmentation: 0-5%, embedding: 5-95%, clustering: 95-100%
                        if phase == "segmentation":
                            overall = int(percent * 0.05)
                        elif phase == "embedding":
                            overall = 5 + int(percent * 0.90)
                        elif phase == "clustering":
                            overall = 95 + int(percent * 0.05)
                        else:
                            overall = percent
                        
                        if progress_callback:
                            result = progress_callback(overall, phase)
                            if result is not None:
                                await result
                        
                        log.debug(
                            "Diarization progress",
                            phase=phase,
                            percent=percent,
                            overall=overall,
                        )
                    
                    elif event_type == "diarization.done":
                        log.info("Streaming diarization complete")
                        return event.get("segments", [])
                
                except json.JSONDecodeError:
                    log.warning("Failed to parse SSE event", line=line)
        
        # Shouldn't reach here
        return []
    
    except httpx.HTTPStatusError as e:
        raise SpeachesError(f"Streaming diarization failed: {e.response.status_code}") from e
    except httpx.RequestError as e:
        raise SpeachesError(f"Connection error: {e}") from e
```

### Update `transcribe.py` to use streaming diarization

```python
# In process_job(), replace:
speaker_segments = await speaches.diarize(audio_path)

# With:
async def on_diarization_progress(percent: int, phase: str) -> None:
    await progress.diarizing(percent, f"Diarizing: {phase}")

speaker_segments = await speaches.diarize_streaming(
    audio_path,
    progress_callback=on_diarization_progress,
)
```

## Patch Script

Create `worker/patches/speaches-diarization-progress.sh`:

```bash
#!/bin/bash
# Patch Speaches to add streaming progress to diarization endpoint
#
# This allows our worker to receive progress events during diarization:
# - segmentation phase progress
# - embedding batch progress (main bottleneck)
# - clustering phase progress
#
# IMPORTANT: This patch is specific to speaches version X.X.X
# Pinned version: ghcr.io/speaches-ai/speaches:X.X.X

set -e

DIARIZATION_ROUTER="/home/ubuntu/speaches/src/speaches/routers/diarization.py"
PIPELINE_PY="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/onnx_diarization/pipeline.py"
EMBEDDING_PY="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/onnx_diarization/embedding.py"

# ... patch logic similar to speaches-vad-params.sh ...
```

## Testing

1. Unit tests for `diarize_streaming()` method
2. E2E test for streaming diarization progress
3. Mock speaches should support `stream=true` on diarization endpoint

## Complexity Estimate

- **Router patch**: ~50 lines
- **Pipeline patch**: ~30 lines  
- **Embedding patch**: ~20 lines
- **Worker changes**: ~80 lines
- **Tests**: ~100 lines

Total: ~280 lines of changes across 5 files

## Why Deferred

1. Option C (phase-based) provides reasonable progress with much less complexity
2. Diarization is typically faster than transcription
3. Users already see "diarizing" stage indicator
4. Can revisit if users request smoother diarization progress
