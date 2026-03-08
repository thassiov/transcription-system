# Echo Remote Client Dockerfile
FROM python:3.12-slim

# Install ffmpeg
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application as a package
COPY . /app/client/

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
