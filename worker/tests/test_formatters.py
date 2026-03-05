"""Tests for output formatters."""

import pytest

from worker.formatters import (
    generate_srt,
    generate_txt,
    generate_vtt,
    _format_timestamp_srt,
    _format_timestamp_vtt,
    _format_timestamp_txt,
)


class TestTimestampFormatters:
    """Test timestamp formatting functions."""

    def test_format_timestamp_srt(self) -> None:
        """Test SRT timestamp format (HH:MM:SS,mmm)."""
        assert _format_timestamp_srt(0) == "00:00:00,000"
        assert _format_timestamp_srt(1.5) == "00:00:01,500"
        assert _format_timestamp_srt(65.123) == "00:01:05,123"
        assert _format_timestamp_srt(3661.5) == "01:01:01,500"

    def test_format_timestamp_vtt(self) -> None:
        """Test VTT timestamp format (HH:MM:SS.mmm)."""
        assert _format_timestamp_vtt(0) == "00:00:00.000"
        assert _format_timestamp_vtt(1.5) == "00:00:01.500"
        assert _format_timestamp_vtt(65.123) == "00:01:05.123"
        assert _format_timestamp_vtt(3661.5) == "01:01:01.500"

    def test_format_timestamp_txt(self) -> None:
        """Test plain text timestamp format."""
        assert _format_timestamp_txt(0) == "00:00"
        assert _format_timestamp_txt(65) == "01:05"
        assert _format_timestamp_txt(3661) == "01:01:01"


class TestGenerateSrt:
    """Test SRT generation."""

    def test_basic_srt(self, sample_transcript: dict) -> None:
        """Test basic SRT generation."""
        srt = generate_srt(sample_transcript)

        assert "1\n" in srt
        assert "00:00:00,000 --> 00:00:02,000" in srt
        assert "[SPEAKER_00] Hello world." in srt
        assert "2\n" in srt
        assert "[SPEAKER_01] How are you?" in srt

    def test_srt_without_speakers(self, sample_transcript: dict) -> None:
        """Test SRT without speaker labels."""
        srt = generate_srt(sample_transcript, include_speakers=False)

        assert "[SPEAKER_00]" not in srt
        assert "Hello world." in srt

    def test_srt_skips_invalid_segments(self) -> None:
        """Test that invalid segments are skipped."""
        transcript = {
            "segments": [
                {"start": 2.0, "end": 1.0, "text": "Invalid"},  # end <= start
                {"start": 0.0, "end": 1.0, "text": "Valid"},
            ]
        }
        srt = generate_srt(transcript)

        assert "Invalid" not in srt
        assert "Valid" in srt

    def test_srt_skips_empty_text(self) -> None:
        """Test that empty text segments are skipped."""
        transcript = {
            "segments": [
                {"start": 0.0, "end": 1.0, "text": ""},
                {"start": 1.0, "end": 2.0, "text": "  "},
                {"start": 2.0, "end": 3.0, "text": "Valid"},
            ]
        }
        srt = generate_srt(transcript)

        # Only one subtitle entry
        assert srt.count("-->") == 1
        assert "Valid" in srt


class TestGenerateVtt:
    """Test VTT generation."""

    def test_basic_vtt(self, sample_transcript: dict) -> None:
        """Test basic VTT generation."""
        vtt = generate_vtt(sample_transcript)

        assert vtt.startswith("WEBVTT\n")
        assert "00:00:00.000 --> 00:00:02.000" in vtt
        assert "<v SPEAKER_00>Hello world." in vtt
        assert "<v SPEAKER_01>How are you?" in vtt

    def test_vtt_without_speakers(self, sample_transcript: dict) -> None:
        """Test VTT without speaker labels."""
        vtt = generate_vtt(sample_transcript, include_speakers=False)

        assert "<v " not in vtt
        assert "Hello world." in vtt


class TestGenerateTxt:
    """Test plain text generation."""

    def test_basic_txt(self, sample_transcript: dict) -> None:
        """Test basic plain text generation."""
        txt = generate_txt(sample_transcript)

        assert "# Transcription" in txt
        assert "# Duration: 5.0s" in txt
        assert "# Language: en" in txt
        assert "# Speakers: SPEAKER_00, SPEAKER_01" in txt
        assert "[00:00]" in txt
        assert "[SPEAKER_00]" in txt
        assert "Hello world." in txt

    def test_txt_without_speakers(self, sample_transcript: dict) -> None:
        """Test plain text without speakers."""
        txt = generate_txt(sample_transcript, include_speakers=False)

        assert "[SPEAKER_00]" not in txt
        assert "Hello world." in txt

    def test_txt_without_timestamps(self, sample_transcript: dict) -> None:
        """Test plain text without timestamps."""
        txt = generate_txt(sample_transcript, include_timestamps=False)

        assert "[00:00]" not in txt
        assert "[SPEAKER_00]" in txt
        assert "Hello world." in txt

    def test_txt_hour_timestamps(self) -> None:
        """Test plain text with hour-long recordings."""
        transcript = {
            "duration": 3700.0,
            "language": "en",
            "segments": [
                {"start": 3661.0, "end": 3662.0, "text": "One hour in"},
            ],
        }
        txt = generate_txt(transcript)

        assert "[01:01:01]" in txt
