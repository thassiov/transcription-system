"""Integration tests for transcription flow.

Tests the full transcription pipeline with real broker/worker/database
and mock speaches.
"""

import json

import pytest

from tests.integration.conftest import BROKER_URL, wait_for_job_completion


class TestTranscriptionPipeline:
    """Test complete transcription pipeline."""

    @pytest.mark.timeout(60)
    def test_full_transcription_flow(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test upload -> transcribe -> download result."""
        # 1. Upload file
        files = {"file": ("test-full.wav", sample_audio, "audio/wav")}
        upload_response = http_client.post(f"{BROKER_URL}/upload", files=files)

        assert upload_response.status_code == 202
        data = upload_response.json()
        job_id = data["job_id"]
        file_id = data["file_id"]

        # 2. Wait for completion
        final_status = wait_for_job_completion(http_client, job_id)
        assert final_status["status"] == "successful"

        # 3. Download JSON result
        result_response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "json"},
        )

        assert result_response.status_code == 200
        result = result_response.json()
        assert "text" in result or "segments" in result

    @pytest.mark.timeout(60)
    def test_transcription_with_language(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test transcription with specific language."""
        files = {"file": ("test-lang.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"language": "en"})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]

        final_status = wait_for_job_completion(http_client, job_id)
        assert final_status["status"] == "successful"

        # Verify language was passed through
        job = http_client.get(f"{BROKER_URL}/jobs/{job_id}").json()
        assert job["options"]["language"] == "en"

    @pytest.mark.timeout(60)
    def test_transcription_auto_language(
        self, services_available, clean_db, http_client, sample_audio
    ):
        """Test transcription with auto language detection."""
        files = {"file": ("test-auto-lang.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"language": "auto"})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]

        final_status = wait_for_job_completion(http_client, job_id)
        assert final_status["status"] == "successful"


class TestOutputFormats:
    """Test output format generation."""

    @pytest.mark.timeout(60)
    def test_json_format(self, services_available, clean_db, http_client, sample_audio):
        """Test JSON output format."""
        files = {"file": ("test-json.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"output_formats": ["json"]})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        wait_for_job_completion(http_client, job_id)

        # Download JSON
        response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "json"},
        )
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    @pytest.mark.timeout(60)
    def test_srt_format(self, services_available, clean_db, http_client, sample_audio):
        """Test SRT output format."""
        files = {"file": ("test-srt.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"output_formats": ["srt"]})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        wait_for_job_completion(http_client, job_id)

        # Download SRT
        response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "srt"},
        )
        assert response.status_code == 200
        # SRT format starts with "1" (first subtitle number)
        assert response.text.strip().startswith("1")

    @pytest.mark.timeout(60)
    def test_txt_format(self, services_available, clean_db, http_client, sample_audio):
        """Test TXT output format."""
        files = {"file": ("test-txt.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"output_formats": ["txt"]})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        wait_for_job_completion(http_client, job_id)

        # Download TXT
        response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "txt"},
        )
        assert response.status_code == 200
        assert len(response.text.strip()) > 0

    @pytest.mark.timeout(60)
    def test_multiple_formats(self, services_available, clean_db, http_client, sample_audio):
        """Test requesting multiple output formats."""
        files = {"file": ("test-multi.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"output_formats": ["json", "srt", "txt"]})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        wait_for_job_completion(http_client, job_id)

        # All formats should be available
        for fmt in ["json", "srt", "txt"]:
            response = http_client.get(
                f"{BROKER_URL}/files/{file_id}/result",
                params={"format": fmt},
            )
            assert response.status_code == 200, f"Format {fmt} not available"


class TestDiarization:
    """Test diarization integration."""

    @pytest.mark.timeout(60)
    def test_diarization_enabled(self, services_available, clean_db, http_client, sample_audio):
        """Test transcription with diarization enabled."""
        files = {"file": ("test-diarize.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"diarize": True})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]
        file_id = upload_response.json()["file_id"]

        status = wait_for_job_completion(http_client, job_id)
        assert status["status"] == "successful"

        # Get result and verify speakers
        result_response = http_client.get(
            f"{BROKER_URL}/files/{file_id}/result",
            params={"format": "json"},
        )
        result = result_response.json()

        # Mock speaches should return speakers
        assert "speakers" in result or "segments" in result

    @pytest.mark.timeout(60)
    def test_diarization_disabled(self, services_available, clean_db, http_client, sample_audio):
        """Test transcription with diarization disabled."""
        files = {"file": ("test-no-diarize.wav", sample_audio, "audio/wav")}
        form_data = {"options": json.dumps({"diarize": False})}

        upload_response = http_client.post(
            f"{BROKER_URL}/upload", files=files, data=form_data
        )
        job_id = upload_response.json()["job_id"]

        status = wait_for_job_completion(http_client, job_id)
        assert status["status"] == "successful"

        # Verify diarization was skipped
        job = http_client.get(f"{BROKER_URL}/jobs/{job_id}").json()
        assert job["options"]["diarize"] is False
        # Result should have empty speakers list
        assert job["result"]["speakers"] == []
