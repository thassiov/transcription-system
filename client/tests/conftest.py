"""Pytest configuration and fixtures."""

import pytest

from client.log_setup import setup_logging


@pytest.fixture(autouse=True)
def setup_test_logging() -> None:
    """Setup logging for tests."""
    setup_logging(level="WARNING", json_output=False)
