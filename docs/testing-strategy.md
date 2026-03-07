# Testing Strategy

## Overview

Echo uses a three-tier testing approach:

| Level | Speaches | Database | Speed | Purpose |
|-------|----------|----------|-------|---------|
| **Unit** | Mocked | Mocked | Fast (~2s) | Test individual components |
| **Integration** | Mocked | Real | Medium (~10s) | Test component interactions |
| **E2E** | Real | Real | Slow (~minutes) | Validate real transcription |

## Running Tests

```bash
# All tests
pytest

# With coverage
pytest --cov=broker --cov=worker --cov=client

# By category
pytest broker/tests/ worker/tests/ client/tests/  # Unit
pytest tests/integration/                          # Integration
pytest tests/e2e/                                  # E2E (requires docker)
```

## Current Status

| Metric | Value |
|--------|-------|
| Total tests | 364 |
| Pass rate | 100% |
| Coverage | 84.16% |
| Ruff errors | 0 |
| Mypy errors | 0 |

## Detailed Documentation

See [TEST_PLAN.md](TEST_PLAN.md) for:
- Complete test structure
- Feature coverage matrix
- Mock speaches documentation
- Quality tool configuration
- CI/CD integration guide
