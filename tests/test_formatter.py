"""
Unit tests for orchestrator/formatter.py

These tests run without torch/whisperx installed — formatter is pure Python.
"""

import sys
import os

# Add orchestrator to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'orchestrator'))

import pytest
from formatter import (
    _ts_srt, _ts_vtt, _ts_txt,
    _is_valid_segment,
    to_srt, to_vtt, to_txt, to_json, to_markdown,
    save_all_formats,
)


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

class TestTimestamps:
    def test_srt_sub_minute(self):
        assert _ts_srt(4.5) == "00:00:04,500"

    def test_srt_over_one_hour(self):
        assert _ts_srt(3661.1) == "01:01:01,100"

    def test_vtt_format(self):
        assert _ts_vtt(0.0) == "00:00:00.000"
        assert _ts_vtt(3600.5) == "01:00:00.500"

    def test_txt_sub_hour_omits_hours(self):
        assert _ts_txt(90.0) == "01:30"

    def test_txt_over_one_hour_includes_hours(self):
        assert _ts_txt(3665.0) == "01:01:05"


# ---------------------------------------------------------------------------
# Segment validation
# ---------------------------------------------------------------------------

class TestIsValidSegment:
    def test_valid(self):
        assert _is_valid_segment({"start": 1.0, "end": 2.0}) is True

    def test_equal_start_end_invalid(self):
        assert _is_valid_segment({"start": 1.0, "end": 1.0}) is False

    def test_inverted_invalid(self):
        # m17: WhisperX alignment can produce end < start
        assert _is_valid_segment({"start": 2.0, "end": 1.0}) is False

    def test_zero_start_valid(self):
        assert _is_valid_segment({"start": 0.0, "end": 0.1}) is True


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def simple_result():
    return {
        "duration": 10.0,
        "language": "en",
        "processing_time": 5.0,
        "realtime_factor": 2.0,
        "speakers": ["SPEAKER_00", "SPEAKER_01"],
        "segments": [
            {"start": 0.0, "end": 2.5, "text": "Hello world", "speaker": "SPEAKER_00"},
            {"start": 2.5, "end": 5.0, "text": "How are you", "speaker": "SPEAKER_01"},
            # m17: inverted segment — should be silently skipped
            {"start": 6.0, "end": 5.5, "text": "Bad segment", "speaker": "SPEAKER_00"},
        ],
    }


@pytest.fixture
def result_no_speakers():
    return {
        "duration": 5.0,
        "language": "pt",
        "processing_time": 2.0,
        "realtime_factor": 2.5,
        "speakers": [],
        "segments": [
            {"start": 0.0, "end": 3.0, "text": "Olá mundo"},
        ],
    }


# ---------------------------------------------------------------------------
# to_srt
# ---------------------------------------------------------------------------

class TestToSrt:
    def test_basic_output(self, simple_result):
        srt = to_srt(simple_result)
        assert "00:00:00,000 --> 00:00:02,500" in srt
        assert "Hello world" in srt
        assert "[SPEAKER_00]" in srt

    def test_inverted_segment_skipped(self, simple_result):
        srt = to_srt(simple_result)
        assert "Bad segment" not in srt

    def test_counter_is_sequential(self, simple_result):
        srt = to_srt(simple_result)
        lines = srt.strip().split("\n")
        # First non-empty line should be "1"
        assert lines[0] == "1"
        # After skipping invalid segment, counter should go 1, 2 (not 1, 2, 3)
        assert "3" not in lines

    def test_without_speakers(self, simple_result):
        srt = to_srt(simple_result, include_speakers=False)
        assert "[SPEAKER" not in srt
        assert "Hello world" in srt


# ---------------------------------------------------------------------------
# to_vtt
# ---------------------------------------------------------------------------

class TestToVtt:
    def test_starts_with_webvtt(self, simple_result):
        vtt = to_vtt(simple_result)
        assert vtt.startswith("WEBVTT")

    def test_inverted_segment_skipped(self, simple_result):
        assert "Bad segment" not in to_vtt(simple_result)

    def test_speaker_voice_tag(self, simple_result):
        vtt = to_vtt(simple_result)
        assert "<v SPEAKER_00>" in vtt


# ---------------------------------------------------------------------------
# to_txt
# ---------------------------------------------------------------------------

class TestToTxt:
    def test_header_present(self, simple_result):
        txt = to_txt(simple_result)
        assert "# Transcription" in txt
        assert "# Duration:" in txt
        assert "# Language: en" in txt

    def test_inverted_segment_skipped(self, simple_result):
        assert "Bad segment" not in to_txt(simple_result)

    def test_speaker_change_shown_once(self, simple_result):
        txt = to_txt(simple_result)
        # SPEAKER_00 appears at the start, SPEAKER_01 when it changes
        assert "[SPEAKER_00]" in txt
        assert "[SPEAKER_01]" in txt

    def test_timestamps_optional(self, simple_result):
        txt_no_ts = to_txt(simple_result, include_timestamps=False)
        txt_with_ts = to_txt(simple_result, include_timestamps=True)
        assert "[00:00]" not in txt_no_ts
        assert "[00:00]" in txt_with_ts

    def test_over_one_hour_timestamp(self):
        result = {
            "duration": 7200.0, "language": "en",
            "processing_time": 100.0, "realtime_factor": 72.0,
            "speakers": [],
            "segments": [{"start": 3665.0, "end": 3670.0, "text": "Deep in the file"}],
        }
        txt = to_txt(result, include_timestamps=True)
        # m18: must be HH:MM:SS not MM:SS for > 1 hour
        assert "[01:01:05]" in txt


# ---------------------------------------------------------------------------
# to_json
# ---------------------------------------------------------------------------

class TestToJson:
    def test_roundtrip(self, simple_result):
        import json
        output = to_json(simple_result)
        parsed = json.loads(output)
        assert parsed["language"] == "en"
        assert len(parsed["segments"]) == 3  # JSON doesn't filter invalid segments


# ---------------------------------------------------------------------------
# save_all_formats
# ---------------------------------------------------------------------------

class TestSaveAllFormats:
    def test_saves_requested_formats(self, tmp_path, simple_result):
        base = tmp_path / "output"
        saved = save_all_formats(simple_result, str(base), formats=["json", "srt"])
        assert "json" in saved
        assert "srt" in saved
        assert (tmp_path / "output.json").exists()
        assert (tmp_path / "output.srt").exists()

    def test_unknown_format_ignored(self, tmp_path, simple_result):
        base = tmp_path / "output"
        saved = save_all_formats(simple_result, str(base), formats=["json", "bogus"])
        assert "json" in saved
        assert "bogus" not in saved

    def test_default_formats(self, tmp_path, simple_result):
        base = tmp_path / "output"
        saved = save_all_formats(simple_result, str(base))
        assert set(saved.keys()) >= {"json", "srt", "vtt", "txt"}

    def test_non_ascii_content_preserved(self, tmp_path, result_no_speakers):
        base = tmp_path / "output"
        save_all_formats(result_no_speakers, str(base), formats=["txt"])
        content = (tmp_path / "output.txt").read_text(encoding="utf-8")
        assert "Olá mundo" in content
