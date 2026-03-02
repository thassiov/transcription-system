# Whisper Server - GPU Docker Image
# Runs on Windows with Docker Desktop + WSL2 + NVIDIA GPU

FROM nvidia/cuda:11.8.0-runtime-ubuntu22.04

LABEL maintainer="transcription-system"
LABEL description="WhisperX transcription server with GPU support"

# Prevent interactive prompts
ENV DEBIAN_FRONTEND=noninteractive

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.11 \
    python3.11-venv \
    python3-pip \
    ffmpeg \
    git \
    curl \
    gosu \
    && rm -rf /var/lib/apt/lists/*

# Use python3.11 as default
RUN update-alternatives --install /usr/bin/python python /usr/bin/python3.11 1 \
    && update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.11 1

WORKDIR /app

# Install PyTorch 2.5 with CUDA 11.8 (2.6+ has breaking weights_only change)
RUN pip install --no-cache-dir \
    torch==2.5.1 \
    torchaudio==2.5.1 \
    --index-url https://download.pytorch.org/whl/cu118

# Install WhisperX and dependencies
RUN pip install --no-cache-dir \
    whisperx \
    flask \
    flask-cors \
    python-dotenv

# Copy application
COPY server.py transcribe.py ./

# Create non-root user with home directory for HuggingFace cache
RUN useradd --create-home --shell /bin/false appuser \
    && mkdir -p /app/temp /data \
    && chown -R appuser:appuser /app

# HuggingFace config - cache directory and token
ENV HF_HOME=/home/appuser/.cache/huggingface
ENV HF_TOKEN=""

# Expose port
EXPOSE 9000

# M11: entrypoint chowns /data (named volume, owned by root at container start)
# so appuser can write metrics.json and errors.json
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:9000/health || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "server.py"]
