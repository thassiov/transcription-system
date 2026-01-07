FROM python:3.11-slim

LABEL maintainer="transcription-system"
LABEL description="Transcription Orchestrator - watches directories and sends files to whisper-server"

WORKDIR /app

# Install dependencies
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY watcher.py client.py formatter.py dashboard.py ./

# Create non-root user and uploads directory
RUN useradd --no-create-home --shell /bin/false appuser \
    && mkdir -p /uploads \
    && chown appuser:appuser /uploads

# Volume mount points
VOLUME ["/config", "/data", "/uploads"]

# Dashboard port
EXPOSE 8080

# Default config path
ENV ORCHESTRATOR_CONFIG=/config/config.yaml

USER appuser

CMD ["python", "watcher.py", "/config/config.yaml"]
