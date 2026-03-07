#!/usr/bin/env bash
#
# quality-summary.sh - Display quality report summary
#
# Usage: ./scripts/quality-summary.sh [REPORT_DIR]
#
# Reads the quality reports from .reports/ (or specified dir) and displays
# a formatted summary table.

set -euo pipefail

REPORT_DIR="${1:-.reports}"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m' # No Color

# Check if reports exist
if [[ ! -d "$REPORT_DIR" ]]; then
    echo -e "${RED}Error: Report directory '$REPORT_DIR' not found.${NC}"
    echo "Run 'make quality' first to generate reports."
    exit 1
fi

# Helper functions
get_ruff_errors() {
    if [[ -f "$REPORT_DIR/ruff.txt" ]]; then
        grep -oE "Found [0-9]+ errors" "$REPORT_DIR/ruff.txt" 2>/dev/null | grep -oE "[0-9]+" || echo "0"
    else
        echo "N/A"
    fi
}

get_mypy_errors() {
    if [[ -f "$REPORT_DIR/mypy.txt" ]]; then
        grep -oE "Found [0-9]+ errors" "$REPORT_DIR/mypy.txt" 2>/dev/null | grep -oE "[0-9]+" || echo "0"
    else
        echo "N/A"
    fi
}

get_bandit_issues() {
    if [[ -f "$REPORT_DIR/bandit.txt" ]]; then
        local high=$(grep -E "High:" "$REPORT_DIR/bandit.txt" 2>/dev/null | head -1 | grep -oE "[0-9]+" || echo "0")
        local medium=$(grep -E "Medium:" "$REPORT_DIR/bandit.txt" 2>/dev/null | head -1 | grep -oE "[0-9]+" || echo "0")
        local low=$(grep -E "Low:" "$REPORT_DIR/bandit.txt" 2>/dev/null | head -1 | grep -oE "[0-9]+" || echo "0")
        echo "${high}H ${medium}M ${low}L"
    else
        echo "N/A"
    fi
}

get_pip_audit() {
    if [[ -f "$REPORT_DIR/pip-audit.txt" ]]; then
        if grep -q "No known vulnerabilities" "$REPORT_DIR/pip-audit.txt" 2>/dev/null; then
            echo "Clean"
        else
            grep -c "VULN" "$REPORT_DIR/pip-audit.txt" 2>/dev/null || echo "0"
        fi
    else
        echo "N/A"
    fi
}

get_vulture_items() {
    if [[ -f "$REPORT_DIR/vulture.txt" ]]; then
        wc -l < "$REPORT_DIR/vulture.txt" | tr -d ' '
    else
        echo "N/A"
    fi
}

get_radon_complexity() {
    if [[ -f "$REPORT_DIR/radon-cc.txt" ]]; then
        local blocks=$(grep -oE "^[0-9]+ blocks" "$REPORT_DIR/radon-cc.txt" 2>/dev/null | grep -oE "^[0-9]+" || echo "?")
        local avg=$(grep -oE "Average complexity: [A-F]" "$REPORT_DIR/radon-cc.txt" 2>/dev/null | grep -oE "[A-F]$" || echo "?")
        echo "$avg ($blocks)"
    else
        echo "N/A"
    fi
}

get_test_results() {
    if [[ -f "$REPORT_DIR/pytest.txt" ]]; then
        local passed=$(grep -oE "[0-9]+ passed" "$REPORT_DIR/pytest.txt" 2>/dev/null | tail -1 | grep -oE "^[0-9]+" || echo "0")
        local failed=$(grep -oE "[0-9]+ failed" "$REPORT_DIR/pytest.txt" 2>/dev/null | tail -1 | grep -oE "^[0-9]+" || echo "0")
        if [[ "$failed" -gt 0 ]]; then
            echo "$passed passed, $failed failed"
        else
            echo "$passed passed"
        fi
    else
        echo "N/A"
    fi
}

get_coverage() {
    if [[ -f "$REPORT_DIR/pytest.txt" ]]; then
        grep -oE "Total coverage: [0-9]+\.[0-9]+%" "$REPORT_DIR/pytest.txt" 2>/dev/null | grep -oE "[0-9]+\.[0-9]+%" || \
        grep -oE "^TOTAL.+[0-9]+%" "$REPORT_DIR/pytest.txt" 2>/dev/null | grep -oE "[0-9]+%$" || \
        echo "N/A"
    else
        echo "N/A"
    fi
}

# Status indicators
status_icon() {
    local value="$1"
    local threshold="$2"
    local inverse="${3:-false}"
    
    if [[ "$value" == "N/A" || "$value" == "?" ]]; then
        echo -e "${YELLOW}?${NC}"
    elif [[ "$inverse" == "true" ]]; then
        if [[ "$value" -ge "$threshold" ]]; then
            echo -e "${GREEN}✓${NC}"
        else
            echo -e "${RED}✗${NC}"
        fi
    else
        if [[ "$value" -le "$threshold" ]]; then
            echo -e "${GREEN}✓${NC}"
        else
            echo -e "${YELLOW}!${NC}"
        fi
    fi
}

# Get values
RUFF_ERRORS=$(get_ruff_errors)
MYPY_ERRORS=$(get_mypy_errors)
BANDIT_ISSUES=$(get_bandit_issues)
PIP_AUDIT=$(get_pip_audit)
VULTURE_ITEMS=$(get_vulture_items)
RADON_CC=$(get_radon_complexity)
TEST_RESULTS=$(get_test_results)
COVERAGE=$(get_coverage)

# Extract numeric values for status
RUFF_NUM="${RUFF_ERRORS//[!0-9]/}"
MYPY_NUM="${MYPY_ERRORS//[!0-9]/}"
VULTURE_NUM="${VULTURE_ITEMS//[!0-9]/}"
COVERAGE_NUM="${COVERAGE//[!0-9]/}"

# Print summary
echo ""
echo -e "${BOLD}═══════════════════════════════════════════${NC}"
echo -e "${BOLD}         QUALITY REPORT SUMMARY${NC}"
echo -e "${BOLD}═══════════════════════════════════════════${NC}"
echo ""
printf "  %-20s %s\n" "Check" "Result"
echo "  ────────────────────────────────────────"
printf "  %-20s %s %s\n" "Ruff (lint)" "$RUFF_ERRORS errors" "$(status_icon "${RUFF_NUM:-0}" 50)"
printf "  %-20s %s %s\n" "Mypy (types)" "$MYPY_ERRORS errors" "$(status_icon "${MYPY_NUM:-0}" 50)"
printf "  %-20s %s %s\n" "Bandit (security)" "$BANDIT_ISSUES" "$(if [[ "$BANDIT_ISSUES" == "0H 0M 0L" ]]; then echo -e "${GREEN}✓${NC}"; else echo -e "${YELLOW}!${NC}"; fi)"
printf "  %-20s %s %s\n" "pip-audit (deps)" "$PIP_AUDIT" "$(if [[ "$PIP_AUDIT" == "Clean" ]]; then echo -e "${GREEN}✓${NC}"; else echo -e "${RED}✗${NC}"; fi)"
printf "  %-20s %s %s\n" "Vulture (dead code)" "$VULTURE_ITEMS items" "$(status_icon "${VULTURE_NUM:-0}" 10)"
printf "  %-20s %s %s\n" "Radon (complexity)" "$RADON_CC" "$(if [[ "$RADON_CC" == A* ]]; then echo -e "${GREEN}✓${NC}"; else echo -e "${YELLOW}!${NC}"; fi)"
printf "  %-20s %s %s\n" "Pytest" "$TEST_RESULTS" "$(if [[ "$TEST_RESULTS" == *"failed"* ]]; then echo -e "${RED}✗${NC}"; else echo -e "${GREEN}✓${NC}"; fi)"
printf "  %-20s %s %s\n" "Coverage" "$COVERAGE" "$(status_icon "${COVERAGE_NUM:-0}" 75 true)"
echo ""
echo -e "${BOLD}═══════════════════════════════════════════${NC}"
echo -e "  Reports: ${CYAN}$REPORT_DIR/${NC}"
echo -e "${BOLD}═══════════════════════════════════════════${NC}"
echo ""
