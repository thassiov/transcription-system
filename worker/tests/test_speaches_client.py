"""Tests for Speaches client."""

import pytest

from worker.speaches_client import merge_transcript_with_speakers


class TestMergeTranscriptWithSpeakers:
    """Test speaker merge logic."""

    def test_basic_merge(self) -> None:
        """Test basic merging of speakers into transcript."""
        transcript = {
            "text": "Hello world",
            "language": "en",
            "duration": 5.0,
            "words": [
                {"word": "Hello", "start": 0.0, "end": 0.5},
                {"word": "world", "start": 0.5, "end": 1.0},
                {"word": "How", "start": 2.5, "end": 3.0},
                {"word": "are", "start": 3.0, "end": 3.5},
                {"word": "you", "start": 3.5, "end": 4.0},
            ],
        }

        speaker_segments = [
            {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
            {"start": 2.0, "end": 5.0, "speaker": "SPEAKER_01"},
        ]

        result = merge_transcript_with_speakers(transcript, speaker_segments)

        # Check words have speakers
        assert all("speaker" in w for w in result["words"])
        assert result["words"][0]["speaker"] == "SPEAKER_00"
        assert result["words"][2]["speaker"] == "SPEAKER_01"

        # Check segments are created
        assert len(result["segments"]) == 2
        assert result["segments"][0]["speaker"] == "SPEAKER_00"
        assert result["segments"][1]["speaker"] == "SPEAKER_01"

        # Check speakers list
        assert "SPEAKER_00" in result["speakers"]
        assert "SPEAKER_01" in result["speakers"]

    def test_empty_words(self) -> None:
        """Test handling of empty words list."""
        transcript = {
            "text": "",
            "language": "en",
            "duration": 0,
            "words": [],
        }

        speaker_segments = [
            {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
        ]

        result = merge_transcript_with_speakers(transcript, speaker_segments)

        # Should return original transcript unchanged
        assert result == transcript

    def test_empty_speaker_segments(self) -> None:
        """Test handling of empty speaker segments."""
        transcript = {
            "text": "Hello",
            "language": "en",
            "duration": 1.0,
            "words": [{"word": "Hello", "start": 0.0, "end": 0.5}],
        }

        result = merge_transcript_with_speakers(transcript, [])

        # Should return original transcript unchanged
        assert result == transcript

    def test_unknown_speaker_for_gaps(self) -> None:
        """Test that words in gaps get UNKNOWN speaker."""
        transcript = {
            "text": "Hello",
            "language": "en",
            "duration": 5.0,
            "words": [
                {"word": "Hello", "start": 0.0, "end": 0.5},
                {"word": "gap", "start": 5.0, "end": 5.5},  # Outside all speaker segments
            ],
        }

        speaker_segments = [
            {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
        ]

        result = merge_transcript_with_speakers(transcript, speaker_segments)

        assert result["words"][0]["speaker"] == "SPEAKER_00"
        assert result["words"][1]["speaker"] == "UNKNOWN"

    def test_consecutive_same_speaker_merged(self) -> None:
        """Test that consecutive words from same speaker are merged into one segment."""
        transcript = {
            "text": "Hello world foo bar",
            "language": "en",
            "duration": 4.0,
            "words": [
                {"word": "Hello", "start": 0.0, "end": 0.5},
                {"word": "world", "start": 0.5, "end": 1.0},
                {"word": "foo", "start": 1.0, "end": 1.5},
                {"word": "bar", "start": 1.5, "end": 2.0},
            ],
        }

        speaker_segments = [
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
        ]

        result = merge_transcript_with_speakers(transcript, speaker_segments)

        # All words from same speaker should be in one segment
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "Hello world foo bar"
        assert len(result["segments"][0]["words"]) == 4

    def test_preserves_original_fields(self) -> None:
        """Test that original transcript fields are preserved."""
        transcript = {
            "text": "Hello",
            "language": "fr",
            "duration": 123.45,
            "words": [{"word": "Hello", "start": 0.0, "end": 0.5}],
        }

        speaker_segments = [
            {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
        ]

        result = merge_transcript_with_speakers(transcript, speaker_segments)

        assert result["language"] == "fr"
        assert result["duration"] == 123.45
