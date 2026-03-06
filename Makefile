.PHONY: lint format typecheck test test-e2e clean help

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
	@echo "  test-e2e      Run E2E tests (requires docker compose)"
	@echo "  clean         Remove __pycache__ and .mypy_cache"

lint:
	$(RUFF) check broker/ worker/ client/ tests/

format:
	$(BLACK) broker/ worker/ client/ tests/

format-check:
	$(BLACK) --check broker/ worker/ client/ tests/

typecheck:
	$(MYPY) broker/ worker/ client/

test:
	$(PYTEST) broker/tests/ worker/tests/ client/tests/ tests/test_worker.py -v

test-e2e:
	$(PYTEST) tests/e2e/ -v

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	rm -rf .mypy_cache .ruff_cache .pytest_cache
