# E2E Testing Guide

## Current State

The E2E test infrastructure is complete and all tests pass (32 passed, 1 skipped).

### What Works
- Docker Compose test stack (orchestrator, worker, mocks, postgres)
- File upload → processing → completion pipeline
- Mock services (Speaches, Pyannote) with configurable delays/failures
- Database job tracking and checksum-based duplicate detection
- SQL schema with PL/pgSQL functions and triggers
- Chaos testing (container pause/restart scenarios)
- Cache flush API for test isolation

### Resolved Issues
1. **Pytest hangs** - Fixed by configuring `pytest-timeout` with `thread` method in `pyproject.toml`
2. **In-memory cache conflicts** - Fixed by adding `/api/cache/flush` endpoint and using unique filenames
3. **Slow tests** - Fixed by reducing poll intervals and mock delays in test config

## Project Structure

```
transcription-system/
├── orchestrator/           # File watcher + job manager
│   ├── watcher.py         # Main orchestrator (poll loop, file processing)
│   ├── dashboard.py       # Flask web UI + metrics
│   ├── client.py          # WhisperClient for worker communication
│   ├── jobs.py            # JobManager (DB + local fallback)
│   └── audio.py           # Audio extraction utilities
│
├── worker/                 # GPU worker coordinator
│   ├── server.py          # Flask API coordinating STT + diarization
│   └── docker-compose.yml # Production 3-container stack
│
├── shared/                 # Shared utilities
│   ├── db.py              # PostgreSQL connection + schema init
│   ├── models.py          # SQLAlchemy models
│   ├── jobs.py            # Database job operations
│   └── schema.sql         # PostgreSQL schema (tables, functions, triggers)
│
├── tests/
│   ├── docker-compose.test.yml  # Full test stack
│   ├── Dockerfile.orchestrator  # Test orchestrator image
│   ├── config/test-config.yaml  # Orchestrator config for tests
│   ├── mocks/
│   │   ├── mock_speaches.py     # Mock STT service
│   │   ├── mock_pyannote.py     # Mock diarization service
│   │   ├── Dockerfile.speaches
│   │   └── Dockerfile.pyannote
│   ├── test_e2e_scenarios.py    # Comprehensive E2E tests (33 tests)
│   ├── test_e2e.py              # Basic E2E tests
│   ├── test_integration.py      # Worker API tests
│   ├── test_jobs.py             # Job management unit tests
│   ├── test_audio.py            # Audio extraction unit tests
│   └── test_worker.py           # Merge algorithm unit tests
```

## Running Tests

### Prerequisites
```bash
# Start test stack
docker compose -f tests/docker-compose.test.yml up -d --build

# Wait for healthy
docker compose -f tests/docker-compose.test.yml ps
```

### Unit Tests (no Docker needed)
```bash
source .venv/bin/activate
pytest tests/test_jobs.py tests/test_audio.py tests/test_worker.py -v
```

### Integration Tests (need test stack)
```bash
pytest tests/test_integration.py -v
```

### E2E Tests

```bash
# Run all E2E tests
pytest tests/test_e2e_scenarios.py -v

# Run specific category
pytest tests/test_e2e_scenarios.py -v -k "upload"
pytest tests/test_e2e_scenarios.py -v -k "chaos"
pytest tests/test_e2e_scenarios.py -v -k "queue"
```

### Manual Testing Example

```bash
python -c "
import psycopg2
import requests
import time

conn = psycopg2.connect(host='localhost', port=5433, dbname='transcription', 
                        user='postgres', password='test')

# Clear state
with conn.cursor() as cur:
    cur.execute('DELETE FROM jobs')
conn.commit()

# Flush orchestrator cache
requests.post('http://localhost:8180/api/cache/flush')

# Upload file
sample = b'fLaC' + b'\x00' * 2000
files = {'file': ('test.flac', sample, 'audio/flac')}
resp = requests.post('http://localhost:8180/api/upload', files=files)
filename = resp.json()['filename']

# Wait for completion
for i in range(15):
    time.sleep(1)
    with conn.cursor() as cur:
        cur.execute('SELECT status FROM jobs WHERE source_filename = %s', (filename,))
        row = cur.fetchone()
    if row and row[0] == 'completed':
        print('SUCCESS')
        break
    print(f'[{i+1}s] status={row[0] if row else \"no job\"}')

conn.close()
"
```

## Test Categories in test_e2e_scenarios.py

1. **TestDirectUpload** (4 tests) - Upload API validation
2. **TestWatchDirectory** (2 tests) - File discovery via watch dirs
3. **TestJobQueueStates** (5 tests) - Job state transitions
4. **TestProgressAndMetrics** (5 tests) - Status/metrics endpoints
5. **TestChaosScenarios** (6 tests) - Failure handling
6. **TestWorkerResponsibilities** (3 tests) - Concurrency, cancellation
7. **TestLogging** (4 tests) - JSON log structure
8. **TestResultVerification** (4 tests) - Output validation

## Test Stack Services

| Service | Port | Description |
|---------|------|-------------|
| orchestrator | 8180 | File watcher + dashboard |
| worker | 9100 | GPU worker coordinator |
| mock-speaches | 8100 | Mock Whisper STT |
| mock-pyannote | 5100 | Mock speaker diarization |
| postgres | 5433 | Job queue database |

## Key Fixtures

- `stack_available` - Checks all services are healthy
- `db_connection` - PostgreSQL connection (module-scoped)
- `clean_environment` - Clears jobs table + directories before each test
- `sample_audio` - Minimal FLAC-like content for uploads

## Important Config (tests/config/test-config.yaml)

```yaml
processing:
  poll_interval: 2      # How often orchestrator checks for files
  stable_seconds: 2     # Wait time before processing new files

watch:
  directories:
    - /watch
    - /uploads
  recursive: true
```

## Debugging

```bash
# Check orchestrator logs
docker logs test-orchestrator 2>&1 | tail -50

# Check for processing activity
docker logs test-orchestrator 2>&1 | grep -E "Found|Processing|Complete"

# Check database jobs
docker exec test-postgres psql -U postgres -d transcription \
  -c "SELECT source_filename, status FROM jobs ORDER BY created_at DESC LIMIT 10;"

# Manually trigger orchestrator run_once
docker exec test-orchestrator python -c "
import sys; sys.path.insert(0, '/app')
from watcher import TranscriptionOrchestrator
orch = TranscriptionOrchestrator('/config/test-config.yaml')
orch.run_once()
"
```

## Orchestrator Cache API

The orchestrator maintains an in-memory set of processed files to avoid reprocessing.
For testing, use these endpoints:

```bash
# View cache status
curl http://localhost:8180/api/cache

# Flush entire cache (allows reprocessing all files)
curl -X POST http://localhost:8180/api/cache/flush

# Flush specific files
curl -X POST "http://localhost:8180/api/cache/flush?files=test1.flac,test2.flac"
```

## Pytest Configuration

Key settings in `pyproject.toml`:
```toml
[tool.pytest.ini_options]
timeout = 15                    # Default test timeout
timeout_method = "thread"       # Required for tests using threading
```

The `thread` timeout method properly terminates hanging tests and shows stack traces.
Tests needing longer timeouts use `@pytest.mark.timeout(30)`.

## Recent Fixes

1. **SQL parsing** - `_split_sql_statements()` handles `$$` dollar-quoted PL/pgSQL
2. **Comment handling** - Strip leading `--` comments before checking statement type
3. **Dashboard race** - Handle `FileNotFoundError` when scanning deleted files
4. **Duplicate detection** - Clear jobs table between tests (same checksum issue)
5. **Pytest timeout** - Use `timeout_method = "thread"` for tests with threading
6. **Cache flush API** - Added `/api/cache/flush` endpoint for test isolation
7. **Unique filenames** - Tests use `unique_filename` fixture to avoid cache conflicts
8. **Database disable config** - Added `database.enabled: false` config option for fallback testing
