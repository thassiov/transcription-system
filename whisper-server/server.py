"""
Whisper Transcription Server
Runs on Windows Gaming PC with GTX 1650
"""

import os
import tempfile
import logging
from pathlib import Path
from flask import Flask, request, jsonify
from flask_cors import CORS
from transcribe import transcribe_audio, get_system_info

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app)

# Config
MAX_CONTENT_LENGTH = 5 * 1024 * 1024 * 1024  # 5GB max file size
app.config['MAX_CONTENT_LENGTH'] = MAX_CONTENT_LENGTH

ALLOWED_EXTENSIONS = {'.mp4', '.mkv', '.webm', '.mp3', '.wav', '.m4a', '.ogg', '.flac', '.avi', '.mov'}


def allowed_file(filename):
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    info = get_system_info()
    return jsonify({
        "status": "ok",
        **info
    })


@app.route('/transcribe', methods=['POST'])
def transcribe():
    """
    Transcribe audio/video file
    
    POST /transcribe
    - file: multipart file upload
    - diarize: bool (default: true) - enable speaker diarization
    - language: str (default: auto) - force language code (e.g., 'en', 'pt')
    
    Returns JSON with transcription, segments, and speaker info
    """
    
    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({"error": "No file selected"}), 400
    
    if not allowed_file(file.filename):
        return jsonify({
            "error": f"File type not allowed. Supported: {', '.join(ALLOWED_EXTENSIONS)}"
        }), 400
    
    # Get options
    diarize = request.form.get('diarize', 'true').lower() == 'true'
    language = request.form.get('language', None)
    if language == 'auto':
        language = None
    
    logger.info(f"Received file: {file.filename} (diarize={diarize}, language={language})")
    
    # Save to temp file
    temp_dir = tempfile.mkdtemp()
    temp_path = Path(temp_dir) / file.filename
    
    try:
        file.save(temp_path)
        logger.info(f"Saved to temp: {temp_path} ({temp_path.stat().st_size / 1024 / 1024:.1f} MB)")
        
        # Transcribe
        result = transcribe_audio(
            str(temp_path),
            diarize=diarize,
            language=language
        )
        
        logger.info(f"Transcription complete: {len(result['segments'])} segments")
        
        return jsonify(result)
    
    except Exception as e:
        logger.error(f"Transcription failed: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500
    
    finally:
        # Cleanup temp file
        try:
            if temp_path.exists():
                temp_path.unlink()
            os.rmdir(temp_dir)
        except Exception as e:
            logger.warning(f"Cleanup failed: {e}")


@app.route('/transcribe/status', methods=['GET'])
def status():
    """Check if server is busy (for future queue implementation)"""
    return jsonify({
        "busy": False,
        "queue_length": 0
    })


if __name__ == '__main__':
    logger.info("Starting Whisper Transcription Server...")
    info = get_system_info()
    logger.info(f"System: {info}")
    
    # Run server
    app.run(
        host='0.0.0.0',
        port=9000,
        threaded=False  # Single-threaded to avoid GPU conflicts
    )
