# Echo Test Plan

This document outlines the comprehensive testing strategy for the Echo transcription system.

## Test Categories

| Category | Speaches | Broker/Worker/DB | Purpose |
|----------|----------|------------------|---------|
| **Unit Tests** | N/A | Mocked | Test individual functions/classes in isolation |
| **Integration Tests** | **Mocked** | Real | Test component interactions with fast, deterministic speaches mock |
| **E2E Tests** | **Real** | Real | Validate actual transcription with GPU-accelerated speaches |

---

## Current State Assessment

### Quality Tools Configured

| Tool | Config Location | Status |
|------|-----------------|--------|
| **Ruff** (linting) | `pyproject.toml [tool.ruff]` | Configured, 1038 errors |
| **Mypy** (type checking) | `pyproject.toml [tool.mypy]` | Configured, 192 errors |
| **Pytest** (testing) | `pyproject.toml [tool.pytest]` | Configured |
| **Coverage** | `pyproject.toml [tool.coverage]` | Configured, target 75% |
| **Pre-commit** | `.pre-commit-config.yaml` | Configured |

### Current Test Count

| Component | Test Files | Test Functions | Status |
|-----------|------------|----------------|--------|
| Broker | 8 | ~60 | 1 failing |
| Worker | 8 | 72 | Passing |
| Client | 8 | ~50 | Unknown |
| E2E | 1 | ~25 | Requires docker-compose |

### Code Quality Issues

**Ruff Errors (1038 total):**
| Code | Count | Description |
|------|-------|-------------|
| S101 | 549 | Assert in non-test code (most are in tests, config issue) |
| W293 | 124 | Whitespace issues |
| ANN001 | 76 | Missing type annotations |
| ANN201 | 65 | Missing return type annotations |
| ARG002 | 59 | Unused arguments |
| F401 | 28 | Unused imports |
| PLC0415 | 22 | Import outside top level |

**Mypy Errors (192 total):**
- Most are `no-untyped-def` in test files
- Some actual type mismatches (e.g., `job_id` UUID vs int)

---

## Feature Map

### Broker Features

| Feature | Module | Unit Tests | Integration | E2E |
|---------|--------|------------|-------------|-----|
| **File Upload** | `routes/upload.py` | test_routes_upload.py | test_echo_e2e.py | Yes |
| **File Storage** | `services/storage.py` | test_storage.py | - | Yes |
| **File Processing** | `services/file_processor.py` | test_file_processor.py | - | Yes |
| **Job Queue (PGQueuer)** | `services/job_service.py` | - | - | Yes |
| **Job Status API** | `routes/jobs.py` | test_routes_jobs.py | test_echo_e2e.py | Yes |
| **File Results API** | `routes/files.py` | test_routes_files.py | test_echo_e2e.py | Yes |
| **Progress Listener** | `services/progress_listener.py` | - | - | Yes |
| **Health Check** | `routes/health.py` | test_routes_health.py | test_echo_e2e.py | Yes |
| **Metrics** | - | - | test_echo_e2e.py | Yes |
| **Models** | `models.py` | test_models.py (FAILING) | - | - |
| **Config** | `config.py` | test_config.py | - | - |

### Worker Features

| Feature | Module | Unit Tests | Integration | E2E |
|---------|--------|------------|-------------|-----|
| **Broker Client** | `broker_client.py` | test_broker_client.py | - | Yes |
| **Speaches Client** | `speaches_client.py` | test_speaches_client.py (partial) | - | Yes |
| - Health check | | Missing | - | - |
| - Init status | | Missing | - | - |
| - Streaming transcription | | Missing | - | - |
| - Streaming diarization | | **Missing (NEW)** | - | - |
| **Progress Reporter** | `progress.py` | test_progress.py | - | Yes |
| - Diarizing with message | | **Missing (NEW)** | - | - |
| **Transcribe Pipeline** | `transcribe.py` | test_transcribe.py | - | Yes |
| - Diarization progress | | **Missing (NEW)** | - | - |
| **Output Formatters** | `formatters.py` | test_formatters.py | - | Yes |
| **Merge Speakers** | `speaches_client.py` | test_speaches_client.py | - | Yes |
| **Job Handler (PGQueuer)** | `main.py` | Missing | - | Yes |
| **Config** | `config.py` | test_config.py | - | - |
| **Metrics** | `metrics.py` | test_metrics.py | - | Yes |

### Client Features

| Feature | Module | Unit Tests | Integration | E2E |
|---------|--------|------------|-------------|-----|
| **File Scanner** | `scanner.py` | test_scanner.py | - | - |
| **File Registry** | `registry.py` | test_registry.py | - | - |
| **File Organizer** | `organizer.py` | test_organizer.py | - | - |
| **Audio Extractor** | `extractor.py` | test_extractor.py | - | - |
| **Broker Client** | `broker_client.py` | test_broker_client.py | - | - |
| **Main CLI** | `main.py` | test_main.py | - | - |
| **Config** | `config.py` | test_config.py | - | - |

### Speaches Patches (Worker-side)

| Patch | Purpose | Tested In |
|-------|---------|-----------|
| `speaches-download-status.sh` | Model download progress API | Manual only |
| `speaches-vad-params.sh` | Streaming transcription events | E2E |
| `speaches-diarization-progress.sh` | Diarization phase logging | Manual only |
| `speaches-diarization-streaming.sh` | Streaming diarization SSE | **NEW - Needs tests** |

### Mock Speaches Features

| Feature | Implemented | Matches Real Speaches |
|---------|-------------|----------------------|
| `/health` | Yes | Yes |
| `/v1/audio/transcriptions` (sync) | Yes | Yes |
| `/v1/audio/transcriptions` (stream) | Partial | **No - needs update** |
| `/v1/audio/diarization` (sync) | Yes | Yes |
| `/v1/audio/diarization` (stream) | **Missing** | **No - needs adding** |
| `/v1/downloads/status` | **Missing** | **No - needs adding** |
| `/v1/downloads/init` | **Missing** | **No - needs adding** |

---

## Execution Plan

### Phase 1: Fix Broken Tests & Quality Issues (Priority: Critical)

1. **Fix failing broker test** (`test_models.py::TestUploadResponse::test_creation`)
   - Model schema mismatch (UUID vs int, missing file_id)

2. **Fix ruff configuration**
   - S101 should be ignored in all test files (549 false positives)
   - Fix actual issues (whitespace, unused imports)

3. **Auto-fix ruff issues**
   ```bash
   ruff check --fix broker/ worker/ client/
   ruff format broker/ worker/ client/
   ```

4. **Fix critical mypy errors**
   - Type mismatches in models
   - Add return types to test functions (or ignore in config)

### Phase 2: Add Missing Unit Tests (Priority: High)

1. **Worker - speaches_client.py** (new methods)
   - `test_check_health()`
   - `test_get_init_status()`
   - `test_transcribe_streaming()` with progress callback
   - `test_transcribe_streaming_error_handling()`
   - `test_diarize_streaming()` with progress callback
   - `test_diarize_streaming_error_handling()`
   - `test_diarize_non_streaming()` (existing, verify)

2. **Worker - progress.py** (new functionality)
   - `test_diarizing_with_custom_message()`

3. **Worker - transcribe.py** (new functionality)
   - `test_diarization_progress_callback_wiring()`
   - Verify progress messages match expected format

4. **Worker - main.py** (missing entirely)
   - `test_job_handler_success()`
   - `test_job_handler_failure()`
   - `test_worker_startup()`

### Phase 3: Update Mock Speaches (Priority: High)

The mock speaches needs to match real speaches API for accurate integration tests:

1. **Update streaming transcription format**
   - Change `transcript.progress` to `transcript.segment`
   - Include full segment data (id, start, end, text, words)
   - Add `transcript.done` event

2. **Add streaming diarization**
   - Support `stream=true` parameter
   - Emit `diarization.phase` events
   - Emit `diarization.done` event with segments

3. **Add download status endpoints**
   - `POST /v1/downloads/init`
   - `GET /v1/downloads/status`
   - Simulate download progress

### Phase 4: Integration Tests (Priority: High)

Create tests with real broker/worker/db but mocked speaches:

```
tests/integration/
├── conftest.py           # Fixtures for db, broker client
├── test_upload_flow.py   # Upload -> Queue -> Pick up
├── test_transcription.py # Full transcription with mock
├── test_progress.py      # Progress events through system
├── test_diarization.py   # Diarization with/without speakers
└── test_error_handling.py # Failure scenarios
```

Key test scenarios:
- File upload creates job in queue
- Worker picks up job from queue
- Worker reports progress via NOTIFY
- Broker receives and stores progress
- Worker uploads result to broker
- Result downloadable in multiple formats
- Diarization progress events received
- Error handling and retry logic

### Phase 5: E2E Tests (Priority: Medium)

Verify existing E2E tests work with real speaches:

1. **Environment setup**
   - Document speaches container requirements
   - Create `tests/e2e/docker-compose.real.yml` for real speaches

2. **Update skipped tests**
   - `test_mock_speaches_streaming_endpoint` - Update for real format
   - `test_mock_speaches_diarization_endpoint` - Enable for real speaches

3. **Add new E2E tests**
   - `test_streaming_transcription_progress()`
   - `test_streaming_diarization_progress()`
   - `test_download_model_progress()` (cold start)

### Phase 6: Coverage & Documentation (Priority: Low)

1. **Run coverage report**
   ```bash
   pytest --cov=broker --cov=worker --cov=client --cov-report=html
   ```

2. **Identify coverage gaps**
   - Target: 75% minimum (configured in pyproject.toml)

3. **Document test procedures**
   - How to run unit tests
   - How to run integration tests
   - How to run E2E tests (mock vs real speaches)

---

## Test Commands Reference

```bash
# Unit tests only (fast)
pytest broker/tests/ worker/tests/ client/tests/ -v

# With coverage
pytest --cov=broker --cov=worker --cov=client --cov-report=term-missing

# Integration tests (requires db)
pytest tests/integration/ -v

# E2E tests with mock speaches
docker compose -f tests/e2e/docker-compose.yml up -d
pytest tests/e2e/ -v
docker compose -f tests/e2e/docker-compose.yml down

# E2E tests with real speaches
# Requires speaches running on gaming-pc
ECHO_SPEACHES_URL=http://10.0.0.158:8000 pytest tests/e2e/ -v

# Linting
ruff check broker/ worker/ client/
ruff check --fix broker/ worker/ client/  # Auto-fix

# Type checking
mypy broker/ worker/ client/

# Formatting
ruff format broker/ worker/ client/

# All quality checks
make lint && make typecheck && make test
```

---

## Success Criteria

| Metric | Target | Current |
|--------|--------|---------|
| Unit test pass rate | 100% | ~99% (1 failing) |
| Ruff errors | 0 | 1038 |
| Mypy errors | 0 | 192 |
| Code coverage | ≥75% | Unknown |
| Integration tests | All pass | Not implemented |
| E2E tests (mock) | All pass | Mostly pass |
| E2E tests (real) | All pass | Not verified |

---

## Files to Create/Modify

### New Files
- `tests/integration/conftest.py`
- `tests/integration/test_upload_flow.py`
- `tests/integration/test_transcription.py`
- `tests/integration/test_progress.py`
- `tests/integration/test_diarization.py`
- `tests/integration/test_error_handling.py`
- `worker/tests/test_main.py`

### Files to Update
- `tests/mocks/mock_speaches.py` - Add streaming diarization, fix transcription format
- `worker/tests/test_speaches_client.py` - Add tests for new methods
- `worker/tests/test_progress.py` - Add diarizing with message test
- `worker/tests/test_transcribe.py` - Add diarization progress tests
- `broker/tests/test_models.py` - Fix failing test
- `pyproject.toml` - Fix ruff test file configuration

---

## Appendix: Module Dependency Graph

```
CLIENT
  └── broker_client.py → Broker API

BROKER
  ├── routes/upload.py → file_processor, storage, job_service
  ├── routes/jobs.py → job_service
  ├── routes/files.py → storage, job_service
  ├── routes/health.py → database
  ├── routes/progress.py → progress_listener (SSE)
  ├── services/job_service.py → database, pgqueuer
  ├── services/storage.py → filesystem
  ├── services/file_processor.py → ffmpeg
  └── services/progress_listener.py → database (LISTEN)

WORKER
  ├── main.py → pgqueuer, broker_client, speaches_client, transcribe
  ├── transcribe.py → speaches_client, formatters, progress
  ├── speaches_client.py → Speaches API (HTTP)
  ├── broker_client.py → Broker API (HTTP)
  ├── progress.py → PostgreSQL (NOTIFY)
  └── formatters.py → (pure functions)

SPEACHES (external)
  ├── /v1/audio/transcriptions (sync/stream)
  ├── /v1/audio/diarization (sync/stream)
  ├── /v1/downloads/status
  ├── /v1/downloads/init
  └── /health
```
