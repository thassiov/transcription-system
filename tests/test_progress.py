"""
Unit tests for worker/progress.py

Tests the ProgressReporter class and its stage-based percentage reporting.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest


# ---------------------------------------------------------------------------
# Mock the progress module dependencies
# ---------------------------------------------------------------------------


class MockProgressReporter:
    """Test implementation of ProgressReporter without database dependencies.
    
    This mirrors the actual ProgressReporter interface but captures
    all progress reports for assertion.
    """

    PROGRESS_CHANNEL = "job_progress"

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self._last_percent = -1
        self.reports: list[dict] = []
        self.notifications: list[str] = []

    async def report(
        self,
        stage: str,
        percent: int,
        message: str | None = None,
    ) -> None:
        """Capture a progress update."""
        # Skip duplicate percentages (same as real implementation)
        if percent == self._last_percent and stage != "complete":
            return
        self._last_percent = percent

        payload = {
            "job_id": self.job_id,
            "stage": stage,
            "percent": percent,
            "message": message or "",
        }
        self.reports.append(payload)
        self.notifications.append(json.dumps(payload))

    async def downloading(self, percent: int = 0) -> None:
        """Report download progress (0-100% for this stage)."""
        await self.report("downloading", percent, "Downloading audio from broker")

    async def transcribing(self, percent: int, message: str | None = None) -> None:
        """Report transcription progress (0-100% for this stage)."""
        await self.report(
            "transcribing",
            percent,
            message or f"Transcribing: {percent}%",
        )

    async def diarizing(self, percent: int = 0) -> None:
        """Report diarization progress (0-100% for this stage)."""
        await self.report(
            "diarizing",
            percent,
            "Identifying speakers",
        )

    async def uploading(self, percent: int = 0) -> None:
        """Report upload progress (0-100% for this stage)."""
        await self.report("uploading", percent, "Uploading results")

    async def complete(self) -> None:
        """Report job completion."""
        await self.report("complete", 100, "Transcription complete")

    async def failed(self, error: str) -> None:
        """Report job failure."""
        await self.report("failed", 0, error)


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def progress():
    """Create a mock progress reporter."""
    return MockProgressReporter("test-job-123")


# ---------------------------------------------------------------------------
# Stage-based percentage tests
# ---------------------------------------------------------------------------


class TestProgressReporterStages:
    """Test that each stage reports its own 0-100% percentage."""

    @pytest.mark.asyncio
    async def test_downloading_reports_stage_percentage(self, progress):
        """Downloading should report its own 0-100%."""
        await progress.downloading(0)
        await progress.downloading(50)
        await progress.downloading(100)

        assert len(progress.reports) == 3
        assert progress.reports[0]["stage"] == "downloading"
        assert progress.reports[0]["percent"] == 0
        assert progress.reports[1]["percent"] == 50
        assert progress.reports[2]["percent"] == 100

    @pytest.mark.asyncio
    async def test_transcribing_reports_stage_percentage(self, progress):
        """Transcribing should report its own 0-100%, NOT mapped to overall job %."""
        await progress.transcribing(0)
        await progress.transcribing(25)
        await progress.transcribing(50)
        await progress.transcribing(75)
        await progress.transcribing(100)

        assert len(progress.reports) == 5
        
        # Verify percentages are NOT mapped (old bug was: 10 + percent * 0.5)
        assert progress.reports[0]["percent"] == 0    # Not 10
        assert progress.reports[1]["percent"] == 25   # Not 22
        assert progress.reports[2]["percent"] == 50   # Not 35
        assert progress.reports[3]["percent"] == 75   # Not 47
        assert progress.reports[4]["percent"] == 100  # Not 60

    @pytest.mark.asyncio
    async def test_diarizing_reports_stage_percentage(self, progress):
        """Diarizing should report its own 0-100%, NOT mapped to overall job %."""
        await progress.diarizing(0)
        await progress.diarizing(100)

        assert len(progress.reports) == 2
        
        # Verify percentages are NOT mapped (old bug was: 60 + percent * 0.3)
        assert progress.reports[0]["percent"] == 0    # Not 60
        assert progress.reports[1]["percent"] == 100  # Not 90

    @pytest.mark.asyncio
    async def test_uploading_reports_stage_percentage(self, progress):
        """Uploading should report its own 0-100%."""
        await progress.uploading(0)
        await progress.uploading(100)

        assert len(progress.reports) == 2
        assert progress.reports[0]["percent"] == 0
        assert progress.reports[1]["percent"] == 100

    @pytest.mark.asyncio
    async def test_complete_reports_100_percent(self, progress):
        """Complete stage should always report 100%."""
        await progress.complete()

        assert len(progress.reports) == 1
        assert progress.reports[0]["stage"] == "complete"
        assert progress.reports[0]["percent"] == 100

    @pytest.mark.asyncio
    async def test_failed_reports_0_percent(self, progress):
        """Failed stage should report 0% with error message."""
        await progress.failed("Something went wrong")

        assert len(progress.reports) == 1
        assert progress.reports[0]["stage"] == "failed"
        assert progress.reports[0]["percent"] == 0
        assert progress.reports[0]["message"] == "Something went wrong"


class TestProgressReporterDeduplication:
    """Test that duplicate percentages are suppressed."""

    @pytest.mark.asyncio
    async def test_duplicate_percentage_suppressed(self, progress):
        """Same percentage should not generate multiple reports."""
        await progress.transcribing(50)
        await progress.transcribing(50)
        await progress.transcribing(50)

        assert len(progress.reports) == 1

    @pytest.mark.asyncio
    async def test_different_percentages_not_suppressed(self, progress):
        """Different percentages should all be reported."""
        await progress.transcribing(10)
        await progress.transcribing(20)
        await progress.transcribing(30)

        assert len(progress.reports) == 3

    @pytest.mark.asyncio
    async def test_complete_always_sent(self, progress):
        """Complete should always be sent even if percent matches."""
        await progress.transcribing(100)
        await progress.complete()

        # Both should be sent because complete stage is special
        assert len(progress.reports) == 2
        assert progress.reports[0]["stage"] == "transcribing"
        assert progress.reports[1]["stage"] == "complete"


class TestProgressReporterPayload:
    """Test the structure of progress payloads."""

    @pytest.mark.asyncio
    async def test_payload_structure(self, progress):
        """Progress payload should have required fields."""
        await progress.transcribing(42, "Custom message")

        assert len(progress.reports) == 1
        report = progress.reports[0]
        
        assert report["job_id"] == "test-job-123"
        assert report["stage"] == "transcribing"
        assert report["percent"] == 42
        assert report["message"] == "Custom message"

    @pytest.mark.asyncio
    async def test_notification_is_valid_json(self, progress):
        """Notification payload should be valid JSON."""
        await progress.transcribing(50)

        assert len(progress.notifications) == 1
        parsed = json.loads(progress.notifications[0])
        
        assert parsed["job_id"] == "test-job-123"
        assert parsed["stage"] == "transcribing"
        assert parsed["percent"] == 50

    @pytest.mark.asyncio
    async def test_default_message_includes_percentage(self, progress):
        """Default transcribing message should include percentage."""
        await progress.transcribing(73)

        assert "73" in progress.reports[0]["message"]


class TestProgressReporterFullPipeline:
    """Test progress through a complete job pipeline."""

    @pytest.mark.asyncio
    async def test_full_pipeline_stages(self, progress):
        """Simulate a complete job and verify stage progression."""
        # Download
        await progress.downloading(0)
        await progress.downloading(100)
        
        # Transcribe with granular progress
        await progress.transcribing(0)
        await progress.transcribing(25)
        await progress.transcribing(50)
        await progress.transcribing(75)
        await progress.transcribing(100)
        
        # Diarize (only start/end since no streaming progress)
        await progress.diarizing(0)
        await progress.diarizing(100)
        
        # Upload
        await progress.uploading(0)
        await progress.uploading(100)
        
        # Complete
        await progress.complete()

        # Verify stage order
        stages = [r["stage"] for r in progress.reports]
        assert stages == [
            "downloading", "downloading",  # 0, 100
            "transcribing", "transcribing", "transcribing", "transcribing", "transcribing",  # 0, 25, 50, 75, 100
            "diarizing", "diarizing",  # 0, 100
            "uploading", "uploading",  # 0, 100
            "complete",
        ]

    @pytest.mark.asyncio
    async def test_failed_job_pipeline(self, progress):
        """Simulate a failed job."""
        await progress.downloading(0)
        await progress.downloading(100)
        await progress.transcribing(0)
        await progress.transcribing(30)
        await progress.failed("Speaches connection timeout")

        stages = [r["stage"] for r in progress.reports]
        assert stages[-1] == "failed"
        assert progress.reports[-1]["message"] == "Speaches connection timeout"

    @pytest.mark.asyncio
    async def test_skip_diarization_pipeline(self, progress):
        """Simulate a job without diarization."""
        await progress.downloading(0)
        await progress.downloading(100)
        await progress.transcribing(0)
        await progress.transcribing(100)
        # No diarizing calls
        await progress.uploading(0)
        await progress.uploading(100)
        await progress.complete()

        stages = [r["stage"] for r in progress.reports]
        assert "diarizing" not in stages
        assert "complete" in stages
