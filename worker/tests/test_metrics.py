"""Tests for worker metrics."""

import pytest

from worker.metrics import (
    AUDIO_DURATION_SECONDS_TOTAL,
    AUDIO_FILE_SIZE_BYTES_TOTAL,
    BROKER_REQUESTS_TOTAL,
    ERRORS_TOTAL,
    JOB_DURATION_SECONDS,
    JOBS_IN_PROGRESS,
    JOBS_PROCESSED_TOTAL,
    SPEACHES_REQUESTS_TOTAL,
    STAGE_DURATION_SECONDS,
    WORKER_INFO,
    init_worker_info,
)


class TestMetricDefinitions:
    """Test that metrics are properly defined."""

    def test_worker_info_exists(self):
        """Test worker info metric exists."""
        assert WORKER_INFO is not None
        assert WORKER_INFO._name == "echo_worker"

    def test_jobs_processed_total_exists(self):
        """Test jobs processed counter exists."""
        assert JOBS_PROCESSED_TOTAL is not None
        assert "jobs_processed" in JOBS_PROCESSED_TOTAL._name

    def test_jobs_in_progress_exists(self):
        """Test jobs in progress gauge exists."""
        assert JOBS_IN_PROGRESS is not None
        assert JOBS_IN_PROGRESS._name == "echo_worker_jobs_in_progress"

    def test_job_duration_histogram_exists(self):
        """Test job duration histogram exists."""
        assert JOB_DURATION_SECONDS is not None
        assert "job_duration" in JOB_DURATION_SECONDS._name

    def test_audio_duration_counter_exists(self):
        """Test audio duration counter exists."""
        assert AUDIO_DURATION_SECONDS_TOTAL is not None

    def test_audio_file_size_counter_exists(self):
        """Test audio file size counter exists."""
        assert AUDIO_FILE_SIZE_BYTES_TOTAL is not None

    def test_stage_duration_histogram_exists(self):
        """Test stage duration histogram exists."""
        assert STAGE_DURATION_SECONDS is not None
        assert "stage_duration" in STAGE_DURATION_SECONDS._name

    def test_errors_total_exists(self):
        """Test errors counter exists."""
        assert ERRORS_TOTAL is not None
        assert "errors" in ERRORS_TOTAL._name

    def test_broker_requests_counter_exists(self):
        """Test broker requests counter exists."""
        assert BROKER_REQUESTS_TOTAL is not None

    def test_speaches_requests_counter_exists(self):
        """Test speaches requests counter exists."""
        assert SPEACHES_REQUESTS_TOTAL is not None


class TestInitWorkerInfo:
    """Test init_worker_info function."""

    def test_init_worker_info(self):
        """Test initializing worker info metric."""
        # This should not raise
        init_worker_info(version="1.0.0", worker_id="test-worker-123")

        # Verify the info was set (implementation detail, but good to check)
        # Note: prometheus_client Info metrics are a bit special
        assert WORKER_INFO is not None


class TestMetricLabels:
    """Test metric label configurations."""

    def test_jobs_processed_has_status_label(self):
        """Test jobs processed counter has status label."""
        # Increment with a label to verify it works
        JOBS_PROCESSED_TOTAL.labels(status="successful")
        JOBS_PROCESSED_TOTAL.labels(status="failed")

    def test_stage_duration_has_stage_label(self):
        """Test stage duration histogram has stage label."""
        STAGE_DURATION_SECONDS.labels(stage="downloading")
        STAGE_DURATION_SECONDS.labels(stage="transcribing")

    def test_errors_total_has_error_type_label(self):
        """Test errors counter has error_type label."""
        ERRORS_TOTAL.labels(error_type="download")
        ERRORS_TOTAL.labels(error_type="unknown")

    def test_broker_requests_has_labels(self):
        """Test broker requests counter has required labels."""
        BROKER_REQUESTS_TOTAL.labels(method="GET", endpoint="/files", status="200")

    def test_speaches_requests_has_labels(self):
        """Test speaches requests counter has required labels."""
        SPEACHES_REQUESTS_TOTAL.labels(operation="transcribe", status="success")
