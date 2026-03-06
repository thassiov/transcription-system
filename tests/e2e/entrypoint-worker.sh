#!/bin/bash
set -e

# Wait for postgres to be ready
echo "Waiting for PostgreSQL..."
until python -c "import asyncpg, asyncio; asyncio.run(asyncpg.connect('$ECHO_WORKER_DATABASE_URL'))" 2>/dev/null; do
    echo "PostgreSQL not ready, waiting..."
    sleep 1
done
echo "PostgreSQL is ready"

# Verify PGQueuer schema exists (broker should have installed it)
echo "Verifying PGQueuer schema..."
python -m pgqueuer --pg-dsn "$ECHO_WORKER_DATABASE_URL" verify 2>&1 || {
    echo "PGQueuer schema not found, installing..."
    python -m pgqueuer --pg-dsn "$ECHO_WORKER_DATABASE_URL" install 2>&1 || true
}

# Start the worker
echo "Starting Echo Worker..."
exec python -m worker.main
