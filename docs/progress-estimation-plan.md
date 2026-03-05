# Progress Estimation Plan

## Goal

Provide real-time progress feedback during transcription so users aren't blind to what's happening. Currently, transcription just runs silently until complete.

## Current State

### What We Have

1. **VAD endpoint working** - Speaches' `/v1/audio/speech/timestamps` returns speech segments:
   ```json
   [
     {"start": 736, "end": 5088},
     {"start": 15520, "end": 16224},
     {"start": 19616, "end": 22144},
     {"start": 23616, "end": 28704}
   ]
   ```
   Values are in milliseconds. We convert to seconds.

2. **VAD is called first** - In `process_audio()`, we call `get_vad_segments()` before transcription:
   ```
   Stage: analyzing     → VAD runs (~0.8s for 30s audio)
   Stage: transcribing  → Speaches runs
   Stage: diarizing     → Pyannote runs (if enabled)
   Stage: merging       → Combine results
   ```

3. **VAD results logged** - We log segment count and total speech duration:
   ```
   "VAD complete: 4 segments, 12.7s of speech detected"
   ```

4. **Pyannote has progress** - Pyannote streams progress during diarization:
   ```json
   {"stage": "segmentation", "progress": 45, "total": 100, "percent": 45}
   ```

### What's Missing

**Speaches transcription has NO progress** - It's a single HTTP call that blocks until complete. We don't know if it's 10% or 90% done.

## The Problem

Speaches offers two modes:

### Sync Mode (current)
```python
POST /v1/audio/transcriptions
response_format=verbose_json
```
- Blocks until complete
- Returns full result with word timestamps
- **No progress during processing**

### Streaming Mode
```python
POST /v1/audio/transcriptions
stream=true
```
- Returns SSE events as transcription proceeds
- Each event is a text delta (one per VAD segment)
- **BUT**: Only returns text, NOT timestamps
- Final event is just "done", no full result

## Options for Progress Estimation

### Option A: VAD Pre-Analysis Only (Simplest)

Don't try to track real-time progress during transcription. Instead:

1. VAD runs first (~0.1s per minute of audio)
2. Log useful info: "Detected 12.7s of speech in 4 segments"
3. Transcription runs (sync, blocking)
4. Log when complete: "Transcribed in 5.2s (5.8x realtime)"

**Pros:**
- Simple, no code changes needed (already working)
- Accurate duration estimate before transcription starts
- Single Speaches call

**Cons:**
- No real-time progress bar during transcription
- User waits without feedback

### Option B: Streaming + VAD Segment Matching

Use streaming mode and match text deltas to VAD segments:

1. VAD runs first → get segment boundaries
2. Call Speaches streaming endpoint
3. Count text deltas as they arrive
4. Progress = `segment[n].end / total_duration * 100`
5. After streaming completes, call sync endpoint to get timestamps

**Pros:**
- Real-time progress during transcription
- Accurate (VAD segments match Speaches internal VAD)

**Cons:**
- Calls Speaches TWICE (streaming + sync)
- Doubles transcription time
- More complex code

### Option C: Streaming + Reconstruct Timestamps from VAD

Same as Option B, but skip the second sync call:

1. VAD runs first → get segment boundaries with timestamps
2. Call Speaches streaming endpoint
3. Collect text deltas
4. Match delta N to VAD segment N
5. Reconstruct timestamps from VAD data

**Pros:**
- Real-time progress
- Single Speaches call
- No doubled processing time

**Cons:**
- Assumes 1:1 mapping between deltas and VAD segments (needs verification)
- Word-level timestamps lost (only segment-level)
- May not match exactly what sync endpoint returns

### Option D: Time-Based Estimation

Estimate progress based on elapsed time vs expected duration:

1. VAD runs first → get total speech duration
2. Estimate transcription time: `speech_duration / rtf` (rtf ≈ 5-10x realtime)
3. Start transcription (sync)
4. In background thread, update progress every second based on elapsed time
5. Actual completion may be faster/slower than estimate

**Pros:**
- Simple implementation
- No extra Speaches calls
- Gives user something to look at

**Cons:**
- Inaccurate (RTF varies by content)
- Can show 90% then wait, or jump from 50% to done
- Feels fake

## Recommendation

**Start with Option A** (VAD pre-analysis only):
- Already implemented
- Provides useful info (speech duration, segment count)
- No extra complexity

**Enhance logging to include:**
- Before transcription: "Analyzing: detected 12.7s of speech in 4 segments"
- During transcription: "Transcribing 30.0s audio (estimated 5-10s)..."
- After transcription: "Complete in 5.2s (5.8x realtime)"

**Later, consider Option C** if real-time progress is needed:
- Requires testing that VAD segments match streaming deltas 1:1
- Requires accepting segment-level (not word-level) timestamps

## Implementation Plan for Option A

### Step 1: Enhance VAD Result Usage

Current code stores VAD result but doesn't use it beyond logging:

```python
vad_result = get_vad_segments(audio_path)
if vad_result:
    logger.info("VAD analysis: %d segments, %.1fs of speech", ...)
```

Change to include in status updates:

```python
vad_result = get_vad_segments(audio_path)
if vad_result:
    set_stage("analyzing", {
        "segments": vad_result["segment_count"],
        "speech_seconds": vad_result["total_speech_seconds"],
        "message": f"Detected {vad_result['total_speech_seconds']:.1f}s of speech"
    })
```

### Step 2: Add Estimated Duration to Transcription Stage

Before calling Speaches:

```python
# Estimate transcription time (RTF typically 5-10x for small model)
estimated_rtf = 6.0
speech_duration = vad_result["total_speech_seconds"] if vad_result else audio_duration
estimated_time = speech_duration / estimated_rtf

set_stage("transcribing", {
    "estimated_seconds": estimated_time,
    "speech_seconds": speech_duration,
    "message": f"Transcribing {speech_duration:.1f}s of speech..."
})
```

### Step 3: Include Timing in Response

Add VAD info to the transcription response:

```python
result = {
    "success": True,
    "text": transcript["text"],
    "segments": merged_segments,
    # ... existing fields ...
    
    # New: VAD analysis info
    "vad": {
        "segment_count": vad_result["segment_count"] if vad_result else None,
        "speech_seconds": vad_result["total_speech_seconds"] if vad_result else None,
    },
    "timing": {
        "vad_seconds": vad_time,
        "transcription_seconds": transcription_time,
        "diarization_seconds": diarization_time,
        "total_seconds": total_time,
    }
}
```

### Step 4: Status Endpoint Enhancement

The `/status` endpoint should show current progress:

```json
{
  "state": "processing",
  "stage": "transcribing",
  "file": "meeting-2024-01-15.mp3",
  "progress": {
    "vad_complete": true,
    "speech_segments": 4,
    "speech_seconds": 12.7,
    "estimated_transcription_seconds": 2.1,
    "transcription_started_at": "2024-01-15T10:30:00Z"
  }
}
```

## Files to Modify

1. **worker/server.py**
   - `process_audio()` - Pass VAD result through stages
   - `set_stage()` - Include progress data
   - `_status` dict - Store VAD info
   - Response building - Include VAD/timing info

2. **orchestrator/client.py** (later)
   - Parse and display progress from worker status
   - Update dashboard with VAD info

## Testing

1. Send 30s audio file to worker
2. Check logs show VAD analysis before transcription
3. Check `/status` endpoint during processing shows VAD info
4. Check response includes timing breakdown

## Future: Option C Implementation

If real-time progress is needed later:

1. Verify VAD segments match streaming deltas (test with various audio)
2. Implement `transcribe_with_streaming()` function
3. Use `TranscriptionProgressTracker` class (already exists, needs integration)
4. Accept segment-level timestamps instead of word-level
5. Benchmark performance difference vs sync mode
