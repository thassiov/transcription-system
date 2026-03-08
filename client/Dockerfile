# Echo Remote Client Dockerfile
#
# Build from repo root:
#   docker build -t echo-client -f client/Dockerfile .
#
FROM python:3.12-slim

# Install ffmpeg
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY client/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy shared audio module (lightweight, no sqlalchemy deps)
COPY shared/__init__.py /app/shared/__init__.py
COPY shared/audio.py /app/shared/audio.py

# Copy application as a package
COPY client/ /app/client/

# Add app to Python path
ENV PYTHONPATH=/app

# Create mount points
VOLUME ["/data", "/registry"]

# Set environment defaults
ENV ECHO_CLIENT_DATA_DIR=/data
ENV ECHO_CLIENT_REGISTRY_DIR=/registry
ENV ECHO_CLIENT_LOG_LEVEL=INFO

ENTRYPOINT ["python", "-m", "client"]
CMD ["--sync"]
