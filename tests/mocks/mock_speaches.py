"""
Mock Speaches (OpenAI-compatible STT) service for integration testing.

Returns canned transcription responses with configurable delays to simulate
realistic processing times without requiring actual GPU inference.

Supports:
- Sync transcription: POST /v1/audio/transcriptions
- Streaming transcription: POST /v1/audio/transcriptions with stream=true
  - Emits: transcript.segment, transcript.done SSE events
- Sync diarization: POST /v1/audio/diarization
- Streaming diarization: POST /v1/audio/diarization with stream=true
  - Emits: diarization.phase, diarization.done SSE events
- Health check: GET /health
- Download status: GET /v1/downloads/status

Environment variables:
    PORT                Server port (default: 8000)
    PROCESSING_DELAY    Simulated processing time in seconds (default: 2.0)
    FAIL_RATE           Probability of returning an error (0.0-1.0, default: 0.0)
"""

import json
import os
import random
import time
from datetime import datetime

from flask import Flask, Response, jsonify, request

app = Flask(__name__)

PORT = int(os.environ.get("PORT", "8000"))
PROCESSING_DELAY = float(os.environ.get("PROCESSING_DELAY", "2.0"))
FAIL_RATE = float(os.environ.get("FAIL_RATE", "0.0"))

# Number of segments for streaming progress simulation
STREAMING_SEGMENTS = 4

# Canned transcription responses
CANNED_RESPONSES = [
    {
        "text": "Hello, this is a test transcription. The quick brown fox jumps over the lazy dog.",
        "language": "en",
        "duration": 5.5,
        "words": [
            {"word": "Hello,", "start": 0.0, "end": 0.5},
            {"word": "this", "start": 0.5, "end": 0.7},
            {"word": "is", "start": 0.7, "end": 0.9},
            {"word": "a", "start": 0.9, "end": 1.0},
            {"word": "test", "start": 1.0, "end": 1.3},
            {"word": "transcription.", "start": 1.3, "end": 2.0},
            {"word": "The", "start": 2.2, "end": 2.4},
            {"word": "quick", "start": 2.4, "end": 2.7},
            {"word": "brown", "start": 2.7, "end": 3.0},
            {"word": "fox", "start": 3.0, "end": 3.3},
            {"word": "jumps", "start": 3.3, "end": 3.6},
            {"word": "over", "start": 3.6, "end": 3.9},
            {"word": "the", "start": 3.9, "end": 4.1},
            {"word": "lazy", "start": 4.1, "end": 4.5},
            {"word": "dog.", "start": 4.5, "end": 5.0},
        ],
        "segments": [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "Hello, this is a test transcription.",
            },
            {
                "start": 2.2,
                "end": 5.0,
                "text": "The quick brown fox jumps over the lazy dog.",
            },
        ],
    },
    {
        "text": "Welcome to the meeting. Today we will discuss the project roadmap and upcoming milestones.",
        "language": "en",
        "duration": 8.0,
        "words": [
            {"word": "Welcome", "start": 0.0, "end": 0.5},
            {"word": "to", "start": 0.5, "end": 0.6},
            {"word": "the", "start": 0.6, "end": 0.8},
            {"word": "meeting.", "start": 0.8, "end": 1.3},
            {"word": "Today", "start": 1.5, "end": 1.9},
            {"word": "we", "start": 1.9, "end": 2.1},
            {"word": "will", "start": 2.1, "end": 2.3},
            {"word": "discuss", "start": 2.3, "end": 2.8},
            {"word": "the", "start": 2.8, "end": 3.0},
            {"word": "project", "start": 3.0, "end": 3.5},
            {"word": "roadmap", "start": 3.5, "end": 4.2},
            {"word": "and", "start": 4.2, "end": 4.4},
            {"word": "upcoming", "start": 4.4, "end": 5.0},
            {"word": "milestones.", "start": 5.0, "end": 5.8},
        ],
        "segments": [
            {"start": 0.0, "end": 1.3, "text": "Welcome to the meeting."},
            {
                "start": 1.5,
                "end": 5.8,
                "text": "Today we will discuss the project roadmap and upcoming milestones.",
            },
        ],
    },
]

# Canned diarization responses (speaker segments)
CANNED_DIARIZATION = [
    {
        "duration": 10.0,
        "segments": [
            {"start": 0.0, "end": 2.5, "speaker": "SPEAKER_00"},
            {"start": 2.5, "end": 5.0, "speaker": "SPEAKER_01"},
            {"start": 5.0, "end": 7.5, "speaker": "SPEAKER_00"},
            {"start": 7.5, "end": 10.0, "speaker": "SPEAKER_01"},
        ],
    },
    {
        "duration": 8.0,
        "segments": [
            {"start": 0.0, "end": 3.0, "speaker": "SPEAKER_00"},
            {"start": 3.0, "end": 8.0, "speaker": "SPEAKER_01"},
        ],
    },
]

# Track requests for testing
_request_history = []


def make_sse_event(event_type: str, data: dict) -> str:
    """Create an SSE event string."""
    payload = {"type": event_type, **data}
    return f"data: {json.dumps(payload)}\n\n"


def generate_streaming_transcription_response(response_data: dict) -> Response:
    """Generate a streaming SSE response with progress events.

    Emits events matching real Speaches format:
    - transcript.segment: Full segment with id, start, end, text, words
    - transcript.done: Final metadata with full text, language, duration
    """

    def generate():
        segments = response_data.get("segments", [])
        words = response_data.get("words", [])
        total_segments = len(segments) if segments else STREAMING_SEGMENTS
        duration = response_data.get("duration", 10.0)
        full_text = response_data.get("text", "")
        language = response_data.get("language", "en")

        # Simulate processing each segment
        segment_delay = PROCESSING_DELAY / max(total_segments, 1)

        for i, segment in enumerate(segments):
            # Find words that belong to this segment
            seg_start = segment.get("start", 0)
            seg_end = segment.get("end", 0)
            segment_words = [
                w for w in words if w.get("start", 0) >= seg_start and w.get("end", 0) <= seg_end
            ]

            # Build full segment object matching Speaches format
            full_segment = {
                "id": i,
                "start": seg_start,
                "end": seg_end,
                "text": segment.get("text", ""),
                "words": segment_words,
            }

            # Emit transcript.segment event
            yield make_sse_event(
                "transcript.segment",
                {
                    "index": i,
                    "total": total_segments,
                    "segment": full_segment,
                },
            )

            # Small delay to simulate processing
            time.sleep(segment_delay)

        # Emit completion event with final metadata
        yield make_sse_event(
            "transcript.done",
            {
                "text": full_text,
                "language": language,
                "duration": duration,
            },
        )

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def generate_streaming_diarization_response(response_data: dict) -> Response:
    """Generate a streaming SSE response for diarization.

    Emits events matching real Speaches format:
    - diarization.phase: Progress through phases (segmentation, embedding, clustering, reconstruction)
    - diarization.done: Final segments with speaker assignments
    """

    def generate():
        segments = response_data.get("segments", [])
        duration = response_data.get("duration", 10.0)

        # Diarization phases with their progress percentages
        phases = [
            ("segmentation", 0, 10),
            ("embedding", 10, 90),
            ("clustering", 90, 95),
            ("reconstruction", 95, 100),
        ]

        phase_delay = PROCESSING_DELAY / len(phases)

        for phase_name, start_percent, end_percent in phases:
            # Emit phase start
            yield make_sse_event(
                "diarization.phase",
                {
                    "phase": phase_name,
                    "status": "start",
                    "percent": start_percent,
                },
            )

            # Simulate phase processing
            time.sleep(phase_delay)

            # Emit phase complete
            yield make_sse_event(
                "diarization.phase",
                {
                    "phase": phase_name,
                    "status": "complete",
                    "percent": end_percent,
                },
            )

        # Emit completion event with segments
        yield make_sse_event(
            "diarization.done",
            {
                "segments": segments,
                "duration": duration,
            },
        )

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    return jsonify(
        {
            "status": "ok",
            "service": "mock-speaches",
            "model": "mock-whisper-large-v3",
        }
    )


@app.route("/v1/audio/transcriptions", methods=["POST"])
def transcribe():
    """
    OpenAI-compatible transcription endpoint.

    Accepts multipart file upload, returns transcription result.

    If stream=true is passed, returns SSE stream with progress events.
    """
    # Check for failure simulation
    if random.random() < FAIL_RATE:
        return jsonify({"error": "Simulated failure"}), 500

    # Get the uploaded file
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    filename = file.filename or "unknown"

    # Read file to get size (simulates receiving the upload)
    content = file.read()
    file_size = len(content)

    # Check if streaming is requested
    stream = request.form.get("stream", "false").lower() == "true"

    # Log the request
    req_info = {
        "timestamp": datetime.now().isoformat(),
        "endpoint": "transcriptions",
        "filename": filename,
        "file_size": file_size,
        "response_format": request.form.get("response_format", "json"),
        "language": request.form.get("language"),
        "stream": stream,
    }
    _request_history.append(req_info)

    # Select a canned response
    response = random.choice(CANNED_RESPONSES).copy()

    # Add some variation based on file size (larger file = longer duration)
    duration_multiplier = max(1.0, file_size / 100000)
    response["duration"] = response["duration"] * duration_multiplier

    if stream:
        # Return streaming SSE response
        return generate_streaming_transcription_response(response)
    # Simulate processing delay for sync mode
    time.sleep(PROCESSING_DELAY)
    return jsonify(response)


@app.route("/v1/audio/diarization", methods=["POST"])
def diarize():
    """
    Speaker diarization endpoint.

    Accepts multipart file upload, returns speaker segments.
    Supports streaming mode with stream=true parameter.
    """
    # Check for failure simulation
    if random.random() < FAIL_RATE:
        return jsonify({"error": "Simulated diarization failure"}), 500

    # Get the uploaded file
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    filename = file.filename or "unknown"

    # Read file to get size
    content = file.read()
    file_size = len(content)

    # Check if streaming is requested
    stream = request.form.get("stream", "false").lower() == "true"

    # Log the request
    req_info = {
        "timestamp": datetime.now().isoformat(),
        "endpoint": "diarization",
        "filename": filename,
        "file_size": file_size,
        "response_format": request.form.get("response_format", "json"),
        "stream": stream,
    }
    _request_history.append(req_info)

    # Return a canned diarization response
    response = random.choice(CANNED_DIARIZATION).copy()

    if stream:
        # Return streaming SSE response with phase events
        return generate_streaming_diarization_response(response)

    # Simulate processing delay (diarization is typically slower)
    time.sleep(PROCESSING_DELAY * 1.5)
    return jsonify(response)


@app.route("/v1/downloads/status", methods=["GET"])
def downloads_status():
    """Model download status endpoint.

    Returns current download status matching real Speaches format.
    Mock always reports ready (no downloads in progress).
    """
    return jsonify(
        {
            "is_downloading": False,
            "current_model": None,
            "progress": None,
        }
    )


@app.route("/v1/downloads/init", methods=["POST"])
def downloads_init():
    """Initialize model download.

    In mock mode, this is a no-op since models are always "ready".
    """
    data = request.get_json() or {}
    model = data.get("model", "mock-whisper-large-v3")

    return jsonify(
        {
            "status": "ready",
            "model": model,
            "message": "Model already loaded (mock)",
        }
    )


@app.route("/requests", methods=["GET"])
def get_requests():
    """Debug endpoint to see request history."""
    return jsonify(_request_history)


@app.route("/requests", methods=["DELETE"])
def clear_requests():
    """Clear request history."""
    _request_history.clear()
    return jsonify({"cleared": True})


@app.route("/config", methods=["GET"])
def get_config():
    """Get current mock configuration."""
    return jsonify(
        {
            "processing_delay": PROCESSING_DELAY,
            "fail_rate": FAIL_RATE,
            "streaming_segments": STREAMING_SEGMENTS,
        }
    )


@app.route("/config", methods=["POST"])
def set_config():
    """Update mock configuration at runtime."""
    global PROCESSING_DELAY, FAIL_RATE, STREAMING_SEGMENTS

    data = request.get_json() or {}
    if "processing_delay" in data:
        PROCESSING_DELAY = float(data["processing_delay"])
    if "fail_rate" in data:
        FAIL_RATE = float(data["fail_rate"])
    if "streaming_segments" in data:
        STREAMING_SEGMENTS = int(data["streaming_segments"])

    return jsonify(
        {
            "processing_delay": PROCESSING_DELAY,
            "fail_rate": FAIL_RATE,
            "streaming_segments": STREAMING_SEGMENTS,
        }
    )


if __name__ == "__main__":
    print(f"Starting Mock Speaches on port {PORT}")
    print(f"Processing delay: {PROCESSING_DELAY}s")
    print(f"Fail rate: {FAIL_RATE}")
    print(f"Streaming segments: {STREAMING_SEGMENTS}")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
