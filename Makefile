.PHONY: lint format typecheck test test-e2e security deadcode complexity audit check-all clean help

PYTHON := python3
RUFF   := ruff
MYPY   := mypy
PYTEST := pytest
BANDIT := bandit
VULTURE := vulture
WILY   := wily

# Source directories
SRC_DIRS := broker/ worker/ client/
TEST_DIRS := broker/tests/ worker/tests/ client/tests/

help:
	@echo "Available targets:"
	@echo ""
	@echo "  Linting & Formatting:"
	@echo "    lint          Run ruff linter"
	@echo "    lint-fix      Run ruff with auto-fix"
	@echo "    format        Run ruff formatter (in-place)"
	@echo "    format-check  Check formatting without modifying files"
	@echo "    typecheck     Run mypy type checker"
	@echo ""
	@echo "  Testing:"
	@echo "    test          Run unit tests"
	@echo "    test-cov      Run unit tests with coverage"
	@echo "    test-e2e      Run E2E tests (requires docker compose)"
	@echo ""
	@echo "  Security & Quality:"
	@echo "    security      Run bandit security scanner"
	@echo "    audit         Run pip-audit for dependency vulnerabilities"
	@echo "    deadcode      Run vulture to find unused code (excludes tests)"
	@echo "    complexity    Show radon complexity report (excludes tests)"
	@echo "    complexity-full  Show radon complexity report (all files)"
	@echo ""
	@echo "  Combined:"
	@echo "    check-all     Run all checks (lint, typecheck, security, test)"
	@echo ""
	@echo "  Maintenance:"
	@echo "    clean         Remove cache directories"

# =============================================================================
# Linting & Formatting
# =============================================================================

lint:
	$(RUFF) check $(SRC_DIRS) tests/

lint-fix:
	$(RUFF) check --fix $(SRC_DIRS) tests/

format:
	$(RUFF) format $(SRC_DIRS) tests/

format-check:
	$(RUFF) format --check $(SRC_DIRS) tests/

typecheck:
	$(MYPY) $(SRC_DIRS)

# =============================================================================
# Testing
# =============================================================================

test:
	$(PYTEST) $(TEST_DIRS) -v

test-cov:
	$(PYTEST) $(TEST_DIRS) --cov=broker --cov=worker --cov=client --cov-report=term-missing --cov-report=html

test-e2e:
	$(PYTEST) tests/e2e/ -v

# =============================================================================
# Security & Quality
# =============================================================================

security:
	$(BANDIT) -r $(SRC_DIRS) -c pyproject.toml

audit:
	pip-audit

deadcode:
	$(VULTURE) $(SRC_DIRS) --min-confidence 80 --exclude "*/tests/*"

complexity:
	@echo "=== Cyclomatic Complexity (excluding tests) ==="
	@radon cc $(SRC_DIRS) -a -s --exclude "*/tests/*"
	@echo ""
	@echo "=== Maintainability Index (excluding tests) ==="
	@radon mi $(SRC_DIRS) -s --exclude "*/tests/*" | grep -v "^$$"

complexity-full:
	@echo "=== Cyclomatic Complexity (all files) ==="
	@radon cc $(SRC_DIRS) -a -s
	@echo ""
	@echo "=== Maintainability Index (all files) ==="
	@radon mi $(SRC_DIRS) -s | grep -v "^$$"

wily-build:
	$(WILY) build $(SRC_DIRS)

wily-rank:
	@$(WILY) rank . maintainability.mi --desc --limit 20
	@echo ""
	@$(WILY) rank . cyclomatic.complexity --desc --limit 20

# =============================================================================
# Combined Checks
# =============================================================================

check-all: lint typecheck security test
	@echo ""
	@echo "All checks passed!"

# =============================================================================
# Maintenance
# =============================================================================

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	rm -rf .mypy_cache .ruff_cache .pytest_cache .wily htmlcov .coverage
