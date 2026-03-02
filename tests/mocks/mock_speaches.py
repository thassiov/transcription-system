"""
Mock Speaches (OpenAI-compatible STT) service for integration testing.

Returns canned transcription responses with configurable delays to simulate
realistic processing times without requiring actual GPU inference.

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
from pathlib import Path

from flask import Flask, Response, jsonify, request

app = Flask(__name__)

PORT = int(os.environ.get("PORT", "8000"))
PROCESSING_DELAY = float(os.environ.get("PROCESSING_DELAY", "2.0"))
FAIL_RATE = float(os.environ.get("FAIL_RATE", "0.0"))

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
            {"start": 1.5, "end": 5.8, "text": "Today we will discuss the project roadmap and upcoming milestones."},
        ],
    },
]

# Track requests for testing
_request_history = []


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    return jsonify({
        "status": "ok",
        "service": "mock-speaches",
        "model": "mock-whisper-large-v3",
    })


@app.route("/v1/audio/transcriptions", methods=["POST"])
def transcribe():
    """
    OpenAI-compatible transcription endpoint.
    
    Accepts multipart file upload, returns transcription result after simulated delay.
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
    
    # Log the request
    req_info = {
        "timestamp": datetime.now().isoformat(),
        "filename": filename,
        "file_size": file_size,
        "response_format": request.form.get("response_format", "json"),
        "language": request.form.get("language"),
    }
    _request_history.append(req_info)
    
    # Simulate processing delay
    time.sleep(PROCESSING_DELAY)
    
    # Return a canned response
    response = random.choice(CANNED_RESPONSES).copy()
    
    # Add some variation based on file size (larger file = longer duration)
    duration_multiplier = max(1.0, file_size / 100000)  # Scale with file size
    response["duration"] = response["duration"] * duration_multiplier
    
    return jsonify(response)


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
    print(f"Starting Mock Speaches on port {PORT}")
    print(f"Processing delay: {PROCESSING_DELAY}s")
    print(f"Fail rate: {FAIL_RATE}")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
