#!/bin/bash
set -e

# Wait for postgres to be ready
echo "Waiting for PostgreSQL..."
until python -c "import asyncpg, asyncio; asyncio.run(asyncpg.connect('$ECHO_WORKER_DATABASE_URL'))" 2>/dev/null; do
    echo "PostgreSQL not ready, waiting..."
    sleep 1
done
echo "PostgreSQL is ready"

# Start the worker
# NOTE: pgqueuer schema must already exist (created by broker entrypoint).
# The worker will fail clearly at runtime if tables are missing.
echo "Starting Echo Worker..."
exec python -m worker.main
