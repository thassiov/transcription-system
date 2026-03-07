.PHONY: lint format typecheck test test-e2e security deadcode complexity audit check-all quality clean help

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

# Output directory for quality reports
REPORT_DIR := .reports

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
	@echo "    quality       Run ALL quality checks, output to .reports/"
	@echo "    quality-summary  Show summary of last quality run"
	@echo "    check-all     Run lint, typecheck, security, test (fails on error)"
	@echo ""
	@echo "  Maintenance:"
	@echo "    clean         Remove cache directories and reports"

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

quality-summary:
	@./scripts/quality-summary.sh $(REPORT_DIR)

# Full quality report - runs all checks and saves to .reports/
quality:
	@mkdir -p $(REPORT_DIR)
	@echo "Running all quality checks..."
	@echo ""
	@# Ruff
	@echo "[1/7] Ruff (linting)..."
	@$(RUFF) check $(SRC_DIRS) > $(REPORT_DIR)/ruff.txt 2>&1 || true
	@$(RUFF) check $(SRC_DIRS) --statistics 2>&1 | tail -20 > $(REPORT_DIR)/ruff-summary.txt || true
	@# Mypy
	@echo "[2/7] Mypy (type checking)..."
	@$(MYPY) $(SRC_DIRS) > $(REPORT_DIR)/mypy.txt 2>&1 || true
	@# Bandit
	@echo "[3/7] Bandit (security)..."
	@$(BANDIT) -r $(SRC_DIRS) -c pyproject.toml -f txt > $(REPORT_DIR)/bandit.txt 2>&1 || true
	@# pip-audit
	@echo "[4/7] pip-audit (dependencies)..."
	@pip-audit > $(REPORT_DIR)/pip-audit.txt 2>&1 || true
	@# Vulture
	@echo "[5/7] Vulture (dead code)..."
	@$(VULTURE) $(SRC_DIRS) --min-confidence 80 --exclude "*/tests/*" > $(REPORT_DIR)/vulture.txt 2>&1 || true
	@# Radon
	@echo "[6/7] Radon (complexity)..."
	@radon cc $(SRC_DIRS) -a -s --exclude "*/tests/*" > $(REPORT_DIR)/radon-cc.txt 2>&1
	@radon mi $(SRC_DIRS) -s --exclude "*/tests/*" > $(REPORT_DIR)/radon-mi.txt 2>&1
	@# Pytest with coverage
	@echo "[7/7] Pytest (tests + coverage)..."
	@$(PYTEST) $(TEST_DIRS) -q --cov=broker --cov=worker --cov=client \
		--cov-report=term-missing > $(REPORT_DIR)/pytest.txt 2>&1 || true
	@# Generate summary
	@echo ""
	@echo "==========================================="
	@echo "          QUALITY REPORT SUMMARY"
	@echo "==========================================="
	@echo ""
	@echo "Ruff (lint):"
	@grep -E "^Found [0-9]+ errors" $(REPORT_DIR)/ruff.txt 2>/dev/null || echo "  No errors found"
	@echo ""
	@echo "Mypy (types):"
	@grep -E "^Found [0-9]+ errors" $(REPORT_DIR)/mypy.txt 2>/dev/null || echo "  No errors found"
	@echo ""
	@echo "Bandit (security):"
	@grep -A3 "Total issues (by severity)" $(REPORT_DIR)/bandit.txt 2>/dev/null | grep -E "Low|Medium|High" || echo "  No issues"
	@echo ""
	@echo "pip-audit (deps):"
	@cat $(REPORT_DIR)/pip-audit.txt | head -1
	@echo ""
	@echo "Vulture (dead code):"
	@wc -l < $(REPORT_DIR)/vulture.txt | xargs -I {} echo "  {} items found"
	@echo ""
	@echo "Radon (complexity):"
	@grep -E "^[0-9]+ blocks" $(REPORT_DIR)/radon-cc.txt || tail -2 $(REPORT_DIR)/radon-cc.txt
	@echo ""
	@echo "Pytest:"
	@grep -E "passed|failed|error" $(REPORT_DIR)/pytest.txt | tail -1
	@grep -E "^TOTAL|coverage" $(REPORT_DIR)/pytest.txt | tail -1 || true
	@echo ""
	@echo "==========================================="
	@echo "Full reports saved to $(REPORT_DIR)/"
	@echo "==========================================="

# =============================================================================
# Maintenance
# =============================================================================

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	rm -rf .mypy_cache .ruff_cache .pytest_cache .wily htmlcov .coverage $(REPORT_DIR)
