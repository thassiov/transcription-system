# Echo E2E Tests

End-to-end tests for the Echo transcription system using Docker Compose.

## Architecture

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   Broker    │────▶│  PostgreSQL │◀────│   Worker    │
│  (FastAPI)  │     │  (PGQueuer) │     │  (PGQueuer) │
└─────────────┘     └─────────────┘     └─────────────┘
                                               │
                                               ▼
                                        ┌─────────────┐
                                        │   Mock      │
                                        │  Speaches   │
                                        └─────────────┘
```

## Quick Start

```bash
# Start the test stack
docker compose -f tests/e2e/docker-compose.yml up -d --build

# Wait for services to be healthy
docker compose -f tests/e2e/docker-compose.yml ps

# Run E2E tests
pytest tests/e2e/test_echo_e2e.py -v

# Cleanup
docker compose -f tests/e2e/docker-compose.yml down -v
```

## Services

| Service | Port | Description |
|---------|------|-------------|
| broker | 8180 | Echo Broker API |
| worker | 9190 | Worker metrics |
| mock-speaches | 8100 | Mock transcription |
| postgres | 5434 | PostgreSQL + PGQueuer |

## Test Categories

### TestHealthEndpoints
- Verify all services are healthy

### TestUploadEndpoint  
- Upload audio files
- Upload with options
- Reject invalid file types

### TestFullPipeline
- Upload → Process → Download complete flow
- Multiple sequential jobs

### TestJobManagement
- List jobs
- Get job status
- Batch status check

### TestMetrics
- Prometheus metrics endpoints

### TestErrorHandling
- Handle Speaches failures

### TestDatabaseState
- Verify database consistency

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| ECHO_BROKER_URL | http://localhost:8180 | Broker API URL |
| ECHO_WORKER_METRICS_URL | http://localhost:9190 | Worker metrics URL |
| ECHO_SPEACHES_URL | http://localhost:8100 | Mock Speaches URL |
| ECHO_POSTGRES_DSN | postgresql://echo:echo@localhost:5434/echo_test | Database DSN |

## Debugging

```bash
# View broker logs
docker logs echo-test-broker -f

# View worker logs  
docker logs echo-test-worker -f

# Check database
docker exec echo-test-postgres psql -U echo -d echo_test \
  -c "SELECT id, status, original_name FROM jobs ORDER BY created_at DESC LIMIT 10;"

# Check mock speaches requests
curl http://localhost:8100/requests
```

## Mock Speaches Configuration

```bash
# Set processing delay (seconds)
curl -X POST http://localhost:8100/config \
  -H "Content-Type: application/json" \
  -d '{"processing_delay": 1.0}'

# Set failure rate (0.0-1.0)
curl -X POST http://localhost:8100/config \
  -H "Content-Type: application/json" \
  -d '{"fail_rate": 0.5}'
```
