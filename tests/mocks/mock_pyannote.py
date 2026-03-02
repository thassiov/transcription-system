"""
Mock Pyannote (speaker diarization) service for integration testing.

Returns canned diarization responses with configurable delays and supports
SSE streaming for progress updates.

Environment variables:
    PORT                Server port (default: 5000)
    PROCESSING_DELAY    Simulated processing time in seconds (default: 3.0)
    FAIL_RATE           Probability of returning an error (0.0-1.0, default: 0.0)
"""

import json
import os
import random
import time
from datetime import datetime

from flask import Flask, Response, jsonify, request

app = Flask(__name__)

PORT = int(os.environ.get("PORT", "5000"))
PROCESSING_DELAY = float(os.environ.get("PROCESSING_DELAY", "3.0"))
FAIL_RATE = float(os.environ.get("FAIL_RATE", "0.0"))

# Canned diarization responses (speaker segments)
CANNED_RESPONSES = [
    # Two speakers having a conversation
    [
        {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
        {"start": 2.2, "end": 5.0, "speaker": "SPEAKER_01"},
        {"start": 5.2, "end": 7.5, "speaker": "SPEAKER_00"},
        {"start": 7.8, "end": 10.0, "speaker": "SPEAKER_01"},
    ],
    # Three speakers
    [
        {"start": 0.0, "end": 1.5, "speaker": "SPEAKER_00"},
        {"start": 1.7, "end": 3.5, "speaker": "SPEAKER_01"},
        {"start": 3.8, "end": 5.5, "speaker": "SPEAKER_02"},
        {"start": 5.8, "end": 7.0, "speaker": "SPEAKER_00"},
        {"start": 7.2, "end": 9.0, "speaker": "SPEAKER_01"},
    ],
    # Single speaker (monologue)
    [
        {"start": 0.0, "end": 3.0, "speaker": "SPEAKER_00"},
        {"start": 3.2, "end": 6.5, "speaker": "SPEAKER_00"},
        {"start": 6.8, "end": 10.0, "speaker": "SPEAKER_00"},
    ],
]

# Progress stages for streaming
PROGRESS_STAGES = [
    {"stage": "loading", "progress": 0},
    {"stage": "segmentation", "progress": 25},
    {"stage": "embedding", "progress": 50},
    {"stage": "clustering", "progress": 75},
    {"stage": "assigning", "progress": 90},
]

# Track requests for testing
_request_history = []


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    return jsonify({
        "status": "ok",
        "service": "mock-pyannote",
        "model": "mock-pyannote/speaker-diarization-3.1",
    })


@app.route("/diarize", methods=["POST"])
def diarize():
    """
    Synchronous diarization endpoint.
    
    Returns speaker segments after simulated processing delay.
    """
    # Check for failure simulation
    if random.random() < FAIL_RATE:
        return jsonify({"success": False, "error": "Simulated failure"}), 500
    
    # Get the uploaded file
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No file provided"}), 400
    
    file = request.files["file"]
    filename = file.filename or "unknown"
    
    # Read file to get size
    content = file.read()
    file_size = len(content)
    
    # Log the request
    req_info = {
        "timestamp": datetime.now().isoformat(),
        "filename": filename,
        "file_size": file_size,
        "streaming": False,
    }
    _request_history.append(req_info)
    
    # Simulate processing delay
    time.sleep(PROCESSING_DELAY)
    
    # Return a canned response
    segments = random.choice(CANNED_RESPONSES)
    speakers = list(set(seg["speaker"] for seg in segments))
    
    return jsonify({
        "success": True,
        "segments": segments,
        "speakers": speakers,
        "duration": max(seg["end"] for seg in segments),
    })


@app.route("/diarize/stream", methods=["POST"])
def diarize_stream():
    """
    Streaming diarization endpoint with SSE progress updates.
    
    Sends progress events during processing, then final result.
    """
    # Check for failure simulation
    if random.random() < FAIL_RATE:
        def error_stream():
            yield f"data: {json.dumps({'done': True, 'error': 'Simulated failure'})}\n\n"
        return Response(error_stream(), mimetype="text/event-stream")
    
    # Get the uploaded file
    if "file" not in request.files:
        def error_stream():
            yield f"data: {json.dumps({'done': True, 'error': 'No file provided'})}\n\n"
        return Response(error_stream(), mimetype="text/event-stream")
    
    file = request.files["file"]
    filename = file.filename or "unknown"
    
    # Read file to get size
    content = file.read()
    file_size = len(content)
    
    # Log the request
    req_info = {
        "timestamp": datetime.now().isoformat(),
        "filename": filename,
        "file_size": file_size,
        "streaming": True,
    }
    _request_history.append(req_info)
    
    # Choose response
    segments = random.choice(CANNED_RESPONSES)
    speakers = list(set(seg["speaker"] for seg in segments))
    
    def generate():
        # Send progress updates
        stage_delay = PROCESSING_DELAY / len(PROGRESS_STAGES)
        
        for stage in PROGRESS_STAGES:
            yield f"data: {json.dumps(stage)}\n\n"
            time.sleep(stage_delay)
        
        # Send final result
        result = {
            "done": True,
            "success": True,
            "segments": segments,
            "speakers": speakers,
            "duration": max(seg["end"] for seg in segments),
        }
        yield f"data: {json.dumps(result)}\n\n"
    
    return Response(generate(), mimetype="text/event-stream")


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
    return jsonify({
        "processing_delay": PROCESSING_DELAY,
        "fail_rate": FAIL_RATE,
    })


@app.route("/config", methods=["POST"])
def set_config():
    """Update mock configuration at runtime."""
    global PROCESSING_DELAY, FAIL_RATE
    
    data = request.get_json() or {}
    if "processing_delay" in data:
        PROCESSING_DELAY = float(data["processing_delay"])
    if "fail_rate" in data:
        FAIL_RATE = float(data["fail_rate"])
    
    return jsonify({
        "processing_delay": PROCESSING_DELAY,
        "fail_rate": FAIL_RATE,
    })


if __name__ == "__main__":
    print(f"Starting Mock Pyannote on port {PORT}")
    print(f"Processing delay: {PROCESSING_DELAY}s")
    print(f"Fail rate: {FAIL_RATE}")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
