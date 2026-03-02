.PHONY: lint format typecheck test test-integration clean help

PYTHON := python3
RUFF   := ruff
BLACK  := black
MYPY   := mypy
PYTEST := pytest

help:
	@echo "Available targets:"
	@echo "  lint          Run ruff linter"
	@echo "  format        Run black formatter (in-place)"
	@echo "  format-check  Check formatting without modifying files"
	@echo "  typecheck     Run mypy type checker"
	@echo "  test          Run unit tests"
	@echo "  test-integration  Run integration tests (requires running whisper server)"
	@echo "  clean         Remove __pycache__ and .mypy_cache"

lint:
	$(RUFF) check whisper-server/ orchestrator/ tests/

format:
	$(BLACK) whisper-server/ orchestrator/ tests/

format-check:
	$(BLACK) --check whisper-server/ orchestrator/ tests/

typecheck:
	$(MYPY) whisper-server/server.py whisper-server/transcribe.py orchestrator/

test:
	$(PYTEST) tests/ -k "not integration"

test-integration:
	$(PYTEST) tests/ -k "integration" -v

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	rm -rf .mypy_cache .ruff_cache .pytest_cache
