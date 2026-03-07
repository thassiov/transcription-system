# Echo Test Plan

This document outlines the testing strategy for the Echo transcription system.

## Test Categories

| Category | Speaches | Broker/Worker/DB | Purpose |
|----------|----------|------------------|---------|
| **Unit Tests** | Mocked | Mocked | Test individual functions/classes in isolation |
| **Integration Tests** | **Mocked** | Real | Test component interactions with fast, deterministic speaches mock |
| **E2E Tests** | **Real** | Real | Validate actual transcription with GPU-accelerated speaches |

---

## Current Status

### Quality Metrics

| Metric | Target | Current | Status |
|--------|--------|---------|--------|
| **Ruff errors** | 0 | 0 | :white_check_mark: |
| **Mypy errors** | 0 | 0 | :white_check_mark: |
| **Test pass rate** | 100% | 100% (364/364) | :white_check_mark: |
| **Code coverage** | >=75% | 84.16% | :white_check_mark: |

### Test Distribution

| Component | Test Files | Tests | Coverage |
|-----------|------------|-------|----------|
| **Broker** | 10 | ~120 | 86% |
| **Worker** | 9 | ~100 | 89% |
| **Client** | 8 | ~95 | 77% |
| **Integration** | 5 | ~50 | - |
| **Total** | 32 | 364 | 84.16% |

### Quality Tools

| Tool | Config Location | Status |
|------|-----------------|--------|
| **Ruff** (linting) | `pyproject.toml [tool.ruff]` | Clean |
| **Mypy** (type checking) | `pyproject.toml [tool.mypy]` | Clean |
| **Pytest** (testing) | `pyproject.toml [tool.pytest]` | Configured |
| **Coverage** | `pyproject.toml [tool.coverage]` | 84.16% |
| **Pre-commit** | `.pre-commit-config.yaml` | Configured |

---

## Test Structure

```
broker/tests/
├── test_config.py              # Configuration validation
├── test_file_processor.py      # Audio extraction, ffmpeg integration
├── test_job_service.py         # Job CRUD, queue operations
├── test_models.py              # Pydantic model validation
├── test_progress_listener.py   # PostgreSQL LISTEN/NOTIFY
├── test_routes_health.py       # Health endpoint
├── test_routes_jobs.py         # Job API endpoints
├── test_routes_upload.py       # Upload endpoint
├── test_state_transitions.py   # Job state machine
└── test_storage.py             # File storage operations

worker/tests/
├── test_broker_client.py       # HTTP client for broker
├── test_config.py              # Worker configuration
├── test_formatters.py          # Output format generation
├── test_main.py                # Job handler, entrypoint
├── test_metrics.py             # Prometheus metrics
├── test_progress.py            # Progress reporting via NOTIFY
├── test_speaches_client.py     # Speaches API client
└── test_transcribe.py          # Transcription pipeline

client/tests/
├── test_broker_client.py       # CLI broker client
├── test_config.py              # Client configuration
├── test_extractor.py           # Audio extraction
├── test_main.py                # CLI commands
├── test_organizer.py           # File organization
├── test_registry.py            # File tracking
└── test_scanner.py             # Directory scanning

tests/integration/
├── conftest.py                 # Fixtures (mock speaches, db)
├── test_upload_flow.py         # Upload -> Queue flow
├── test_transcription.py       # Full transcription with mock
├── test_progress.py            # Progress event flow
├── test_notification_flow.py   # Worker -> Broker notifications
└── test_error_handling.py      # Failure scenarios

tests/e2e/
├── docker-compose.yml          # E2E test environment
├── conftest.py                 # E2E fixtures
└── test_echo_e2e.py            # Full system tests
```

---

## Feature Coverage

### Broker Features

| Feature | Module | Unit | Integration | E2E |
|---------|--------|:----:|:-----------:|:---:|
| File Upload | `routes/upload.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| File Storage | `services/storage.py` | :white_check_mark: | - | :white_check_mark: |
| File Processing | `services/file_processor.py` | :white_check_mark: | - | :white_check_mark: |
| Job Queue (PGQueuer) | `services/job_service.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Job Status API | `routes/jobs.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Progress Listener | `services/progress_listener.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Health Check | `routes/health.py` | :white_check_mark: | - | :white_check_mark: |
| State Transitions | `services/job_service.py` | :white_check_mark: | - | - |
| Config | `config.py` | :white_check_mark: | - | - |

### Worker Features

| Feature | Module | Unit | Integration | E2E |
|---------|--------|:----:|:-----------:|:---:|
| Broker Client | `broker_client.py` | :white_check_mark: | - | :white_check_mark: |
| Speaches Client | `speaches_client.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Progress Reporter | `progress.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Transcribe Pipeline | `transcribe.py` | :white_check_mark: | :white_check_mark: | :white_check_mark: |
| Output Formatters | `formatters.py` | :white_check_mark: | - | :white_check_mark: |
| Job Handler | `main.py` | :white_check_mark: | - | :white_check_mark: |
| Metrics | `metrics.py` | :white_check_mark: | - | :white_check_mark: |
| Config | `config.py` | :white_check_mark: | - | - |

### Client Features

| Feature | Module | Unit | Integration | E2E |
|---------|--------|:----:|:-----------:|:---:|
| File Scanner | `scanner.py` | :white_check_mark: | - | - |
| File Registry | `registry.py` | :white_check_mark: | - | - |
| File Organizer | `organizer.py` | :white_check_mark: | - | - |
| Audio Extractor | `extractor.py` | :white_check_mark: | - | - |
| Broker Client | `broker_client.py` | :white_check_mark: | - | - |
| CLI | `main.py` | :white_check_mark: | - | - |
| Config | `config.py` | :white_check_mark: | - | - |

---

## Mock Speaches

The mock speaches server (`tests/mocks/mock_speaches.py`) provides deterministic responses for integration tests:

| Endpoint | Sync | Streaming | Notes |
|----------|:----:|:---------:|-------|
| `/health` | :white_check_mark: | - | Returns `{"status": "ok"}` |
| `/v1/audio/transcriptions` | :white_check_mark: | :white_check_mark: | SSE with segment events |
| `/v1/audio/diarization` | :white_check_mark: | :white_check_mark: | SSE with phase events |
| `/v1/downloads/status` | :white_check_mark: | - | Model download status |

### Streaming Event Formats

**Transcription (SSE):**
```json
{"type": "transcript.segment", "segment": {"id": 0, "start": 0.0, "end": 2.5, "text": "..."}}
{"type": "transcript.done", "transcript": {...}}
```

**Diarization (SSE):**
```json
{"type": "diarization.phase", "phase": "segmentation", "status": "start", "percent": 0}
{"type": "diarization.phase", "phase": "segmentation", "status": "complete", "percent": 25}
{"type": "diarization.done", "segments": [...]}
```

---

## Running Tests

### Quick Commands

```bash
# All unit tests (fast, no external deps)
pytest broker/tests/ worker/tests/ client/tests/ -v

# With coverage report
pytest --cov=broker --cov=worker --cov=client --cov-report=term-missing

# Integration tests (requires PostgreSQL)
pytest tests/integration/ -v

# E2E tests with mock speaches
docker compose -f tests/e2e/docker-compose.yml up -d
pytest tests/e2e/ -v
docker compose -f tests/e2e/docker-compose.yml down

# E2E tests with real speaches (requires GPU)
ECHO_SPEACHES_URL=http://<speaches-host>:8000 pytest tests/e2e/ -v
```

### Quality Checks

```bash
# Linting
ruff check broker/ worker/ client/

# Type checking
mypy broker/ worker/

# Formatting
ruff format broker/ worker/ client/

# All checks
ruff check . && mypy broker/ worker/ && pytest
```

---

## Configuration

### Ruff Ignores (pyproject.toml)

| Rule | Reason |
|------|--------|
| `E501` | Line length handled by formatter |
| `S104` | Binding to 0.0.0.0 is intentional |
| `S608` | SQL uses parameterized queries ($1, $2) |
| `B008` | FastAPI uses function calls in defaults |
| `ASYNC240` | File ops are quick in asyncio |

### Test File Relaxations

Test files have relaxed rules for:
- `S101` - assert usage
- `S108` - /tmp paths
- `ARG` - unused arguments (fixtures)
- `SIM117` - nested with statements
- `F841` - unused variables

### Mypy Test Relaxations

Test files disable strict checking:
- `type-arg` - generic type parameters
- `var-annotated` - variable annotations
- `union-attr` - union member access

---

## CI/CD Integration

Tests are designed to run in CI:

1. **Unit tests**: No external dependencies, fast (~2s)
2. **Integration tests**: Require PostgreSQL (via testcontainers or service)
3. **E2E tests**: Require full docker-compose stack

Recommended CI stages:
```yaml
stages:
  - lint      # ruff check, mypy
  - test      # pytest (unit + integration)
  - e2e       # docker-compose + pytest e2e
  - coverage  # coverage report
```
