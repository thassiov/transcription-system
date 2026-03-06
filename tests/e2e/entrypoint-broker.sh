#!/bin/bash
set -e

# Wait for postgres to be ready
echo "Waiting for PostgreSQL..."
until python -c "import asyncpg, asyncio; asyncio.run(asyncpg.connect('$ECHO_DATABASE_URL'))" 2>/dev/null; do
    echo "PostgreSQL not ready, waiting..."
    sleep 1
done
echo "PostgreSQL is ready"

# Install PGQueuer schema
echo "Installing PGQueuer schema..."
python -m pgqueuer --pg-dsn "$ECHO_DATABASE_URL" install 2>&1 || {
    echo "PGQueuer schema already installed or install failed (continuing...)"
}

# Start the broker
echo "Starting Echo Broker..."
exec python -m uvicorn broker.main:create_app --factory --host 0.0.0.0 --port 8080
