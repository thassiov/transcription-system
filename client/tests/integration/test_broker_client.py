"""Integration tests for BrokerClient against real broker.

These tests verify the client works correctly with the actual broker API,
including proper handling of job_id (int) and file_id (UUID) types.

Run with: pytest client/tests/integration/test_broker_client.py -v
"""

import pytest

from client.broker_client import BrokerClient, BrokerError
from client.tests.integration.conftest import wait_for_job


class TestBrokerClientHealth:
    """Test health check against real broker."""

    @pytest.mark.asyncio
    async def test_health_check_returns_true(self, broker_available, broker_url):
        """Test that health check works with running broker."""
        async with BrokerClient(base_url=broker_url) as client:
            result = await client.health_check()

        assert result is True


class TestBrokerClientUpload:
    """Test upload functionality against real broker."""

    @pytest.mark.asyncio
    async def test_upload_returns_correct_types(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test that upload returns job_id as int and file_id as string."""
        async with BrokerClient(base_url=broker_url) as client:
            result = await client.upload(sample_audio_file)

        # Verify types
        assert isinstance(result.job_id, int), f"job_id should be int, got {type(result.job_id)}"
        assert isinstance(result.file_id, str), f"file_id should be str, got {type(result.file_id)}"

        # Verify values
        assert result.job_id > 0
        assert len(result.file_id) == 36  # UUID format
        assert result.status == "queued"
        assert result.original_name == "test.wav"

    @pytest.mark.asyncio
    async def test_upload_with_options(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test upload with custom transcription options."""
        options = {
            "language": "en",
            "diarize": False,
            "output_formats": ["json", "txt"],
        }

        async with BrokerClient(base_url=broker_url) as client:
            result = await client.upload(
                sample_audio_file,
                original_name="custom-name.wav",
                options=options,
            )

        assert result.original_name == "custom-name.wav"
        assert result.status == "queued"


class TestBrokerClientGetJob:
    """Test get_job functionality against real broker."""

    @pytest.mark.asyncio
    async def test_get_job_returns_correct_types(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test that get_job returns correct types for job_id and file_id."""
        async with BrokerClient(base_url=broker_url) as client:
            # Upload first
            upload_result = await client.upload(sample_audio_file)

            # Get job status
            job = await client.get_job(upload_result.job_id)

        # Verify types
        assert isinstance(job.job_id, int)
        assert isinstance(job.file_id, str)

        # Verify values match upload
        assert job.job_id == upload_result.job_id
        assert job.file_id == upload_result.file_id
        assert job.original_name == "test.wav"

    @pytest.mark.asyncio
    async def test_get_job_not_found(self, broker_available, broker_url):
        """Test that get_job raises error for non-existent job."""
        async with BrokerClient(base_url=broker_url) as client:
            with pytest.raises(BrokerError) as exc_info:
                await client.get_job(999999)

        assert exc_info.value.status_code == 404


class TestBrokerClientBatchStatus:
    """Test batch status functionality against real broker."""

    @pytest.mark.asyncio
    async def test_batch_status_returns_correct_types(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test that batch status returns dict with int keys."""
        async with BrokerClient(base_url=broker_url) as client:
            # Upload two files
            result1 = await client.upload(sample_audio_file)
            result2 = await client.upload(sample_audio_file)

            # Get batch status
            statuses = await client.get_jobs_batch([result1.job_id, result2.job_id])

        # Verify dict has int keys
        assert isinstance(statuses, dict)
        assert result1.job_id in statuses
        assert result2.job_id in statuses

        # Verify each status has correct types
        for job_id, status in statuses.items():
            assert isinstance(job_id, int)
            assert isinstance(status.job_id, int)
            # file_id may not be present in batch response
            assert status.file_id is None or isinstance(status.file_id, str)

    @pytest.mark.asyncio
    async def test_batch_status_empty_list(self, broker_available, broker_url):
        """Test batch status with empty list returns empty dict."""
        async with BrokerClient(base_url=broker_url) as client:
            statuses = await client.get_jobs_batch([])

        assert statuses == {}


class TestBrokerClientDownload:
    """Test download functionality against real broker.

    Note: These tests require the worker to be running to complete jobs.
    """

    @pytest.mark.asyncio
    async def test_download_uses_file_id(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test that download uses file_id correctly for file retrieval."""
        async with BrokerClient(base_url=broker_url) as client:
            # Upload and wait for completion
            upload_result = await client.upload(sample_audio_file)

            # Wait for job to complete (requires worker running)
            try:
                wait_for_job(broker_url, upload_result.job_id, timeout=30)
            except TimeoutError:
                pytest.skip("Worker not running or job didn't complete")

            # Download results
            result = await client.download_result(
                upload_result.job_id,
                output_formats=["json", "txt"],
            )

        # Verify result has correct types
        assert isinstance(result.job_id, int)
        assert isinstance(result.file_id, str)
        assert result.job_id == upload_result.job_id
        assert result.file_id == upload_result.file_id

        # Verify files were downloaded
        assert "json" in result.files or "txt" in result.files

    @pytest.mark.asyncio
    async def test_download_not_successful_raises_error(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test that download raises error for non-successful job."""
        async with BrokerClient(base_url=broker_url) as client:
            # Upload but don't wait for completion
            upload_result = await client.upload(sample_audio_file)

            # Try to download immediately (job still queued)
            with pytest.raises(BrokerError, match="not successful"):
                await client.download_result(upload_result.job_id)


class TestBrokerClientProgress:
    """Test progress functionality against real broker."""

    @pytest.mark.asyncio
    async def test_get_progress(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test getting job progress."""
        async with BrokerClient(base_url=broker_url) as client:
            # Upload
            upload_result = await client.upload(sample_audio_file)

            # Get progress (may return empty if job hasn't started)
            try:
                progress = await client.get_progress(upload_result.job_id)
                assert isinstance(progress, dict)
            except BrokerError:
                # Progress not available yet is OK
                pass


class TestFullClientFlow:
    """Test complete client workflow against real broker."""

    @pytest.mark.asyncio
    async def test_full_upload_check_download_flow(
        self, broker_available, clean_db, broker_url, sample_audio_file
    ):
        """Test complete flow: upload -> check status -> download."""
        async with BrokerClient(base_url=broker_url) as client:
            # 1. Upload
            upload_result = await client.upload(
                sample_audio_file,
                options={"language": "en", "output_formats": ["json", "txt"]},
            )

            assert isinstance(upload_result.job_id, int)
            assert isinstance(upload_result.file_id, str)

            # 2. Check status
            job = await client.get_job(upload_result.job_id)
            assert job.job_id == upload_result.job_id
            assert job.file_id == upload_result.file_id

            # 3. Wait for completion (requires worker)
            try:
                final_status = wait_for_job(broker_url, upload_result.job_id, timeout=30)
            except TimeoutError:
                pytest.skip("Worker not running or job didn't complete")

            assert final_status["status"] == "successful"

            # 4. Download results
            result = await client.download_result(upload_result.job_id)

            assert result.job_id == upload_result.job_id
            assert result.file_id == upload_result.file_id
            assert len(result.files) > 0
