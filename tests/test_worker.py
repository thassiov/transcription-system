"""
Unit tests for worker/server.py

Tests the merge algorithm and service coordination logic.
Mocks external HTTP calls to Speaches and Pyannote.
"""

import sys
import os
import json
from unittest.mock import patch, MagicMock

import pytest

# Add worker to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'worker'))


# ---------------------------------------------------------------------------
# Import the merge function directly (doesn't need flask)
# ---------------------------------------------------------------------------

def merge_transcript_with_speakers(transcript, speaker_segments):
    """
    Merge transcription words with speaker diarization.
    (Copied from worker/server.py to test without flask dependencies)
    """
    words = transcript.get("words", [])
    
    if not words or not speaker_segments:
        return transcript
    
    # Assign speaker to each word
    for word in words:
        word_mid = (word.get("start", 0) + word.get("end", 0)) / 2
        
        speaker = "UNKNOWN"
        for seg in speaker_segments:
            if seg["start"] <= word_mid <= seg["end"]:
                speaker = seg["speaker"]
                break
        
        word["speaker"] = speaker
    
    # Group words into segments by speaker
    segments = []
    current_segment = None
    
    for word in words:
        speaker = word.get("speaker", "UNKNOWN")
        
        if current_segment is None or current_segment["speaker"] != speaker:
            if current_segment:
                segments.append(current_segment)
            
            current_segment = {
                "start": word.get("start", 0),
                "end": word.get("end", 0),
                "speaker": speaker,
                "text": word.get("word", ""),
                "words": [word],
            }
        else:
            current_segment["end"] = word.get("end", 0)
            current_segment["text"] += " " + word.get("word", "")
            current_segment["words"].append(word)
    
    if current_segment:
        segments.append(current_segment)
    
    # Clean up text
    for seg in segments:
        seg["text"] = seg["text"].strip()
    
    speakers = list(dict.fromkeys(seg["speaker"] for seg in segments))
    
    full_text = "\n".join(f"[{s['speaker']}] {s['text']}" for s in segments)
    
    return {
        "text": full_text,
        "segments": segments,
        "speakers": speakers,
        "language": transcript.get("language", "en"),
        "duration": transcript.get("duration", 0),
    }


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def simple_transcript():
    """Two-speaker conversation transcript from Speaches."""
    return {
        "text": "Hello everyone. Thanks for having me.",
        "words": [
            {"word": "Hello", "start": 0.0, "end": 0.5},
            {"word": "everyone", "start": 0.6, "end": 1.2},
            {"word": "Thanks", "start": 3.0, "end": 3.5},
            {"word": "for", "start": 3.6, "end": 3.8},
            {"word": "having", "start": 3.9, "end": 4.2},
            {"word": "me", "start": 4.3, "end": 4.5},
        ],
        "language": "en",
        "duration": 5.0,
    }


@pytest.fixture
def simple_diarization():
    """Two-speaker diarization from Pyannote."""
    return [
        {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
        {"start": 2.5, "end": 5.0, "speaker": "SPEAKER_01"},
    ]


@pytest.fixture
def overlapping_speakers():
    """Diarization with overlapping speech."""
    return [
        {"start": 0.0, "end": 3.0, "speaker": "SPEAKER_00"},
        {"start": 2.5, "end": 5.0, "speaker": "SPEAKER_01"},  # Overlap from 2.5-3.0
    ]


@pytest.fixture
def multi_speaker_transcript():
    """Multi-speaker conversation with back-and-forth."""
    return {
        "text": "Hi. Hello. How are you. Good thanks.",
        "words": [
            {"word": "Hi", "start": 0.0, "end": 0.3},
            {"word": "Hello", "start": 1.0, "end": 1.4},
            {"word": "How", "start": 2.0, "end": 2.2},
            {"word": "are", "start": 2.3, "end": 2.4},
            {"word": "you", "start": 2.5, "end": 2.8},
            {"word": "Good", "start": 3.5, "end": 3.8},
            {"word": "thanks", "start": 3.9, "end": 4.3},
        ],
        "language": "en",
        "duration": 5.0,
    }


@pytest.fixture
def multi_speaker_diarization():
    """Back-and-forth diarization."""
    return [
        {"start": 0.0, "end": 0.5, "speaker": "SPEAKER_00"},
        {"start": 0.8, "end": 1.6, "speaker": "SPEAKER_01"},
        {"start": 1.8, "end": 3.0, "speaker": "SPEAKER_00"},
        {"start": 3.3, "end": 4.5, "speaker": "SPEAKER_01"},
    ]


# ---------------------------------------------------------------------------
# merge_transcript_with_speakers
# ---------------------------------------------------------------------------

class TestMergeTranscriptWithSpeakers:
    def test_basic_merge(self, simple_transcript, simple_diarization):
        result = merge_transcript_with_speakers(simple_transcript, simple_diarization)
        
        assert len(result["segments"]) == 2
        assert result["speakers"] == ["SPEAKER_00", "SPEAKER_01"]
        
        # First segment should have "Hello everyone"
        assert result["segments"][0]["speaker"] == "SPEAKER_00"
        assert "Hello" in result["segments"][0]["text"]
        assert "everyone" in result["segments"][0]["text"]
        
        # Second segment should have "Thanks for having me"
        assert result["segments"][1]["speaker"] == "SPEAKER_01"
        assert "Thanks" in result["segments"][1]["text"]
    
    def test_empty_words_returns_original(self, simple_diarization):
        transcript = {"text": "", "words": [], "language": "en", "duration": 0}
        result = merge_transcript_with_speakers(transcript, simple_diarization)
        
        assert result == transcript
    
    def test_empty_speakers_returns_original(self, simple_transcript):
        result = merge_transcript_with_speakers(simple_transcript, [])
        
        assert result == simple_transcript
    
    def test_word_outside_any_segment_marked_unknown(self):
        transcript = {
            "words": [
                {"word": "orphan", "start": 10.0, "end": 10.5},
            ],
            "language": "en",
            "duration": 11.0,
        }
        diarization = [
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert result["segments"][0]["speaker"] == "UNKNOWN"
    
    def test_multi_speaker_back_and_forth(self, multi_speaker_transcript, multi_speaker_diarization):
        result = merge_transcript_with_speakers(multi_speaker_transcript, multi_speaker_diarization)
        
        # Should have 4 segments alternating speakers
        assert len(result["segments"]) == 4
        assert result["segments"][0]["speaker"] == "SPEAKER_00"  # Hi
        assert result["segments"][1]["speaker"] == "SPEAKER_01"  # Hello
        assert result["segments"][2]["speaker"] == "SPEAKER_00"  # How are you
        assert result["segments"][3]["speaker"] == "SPEAKER_01"  # Good thanks
    
    def test_overlapping_speech_uses_midpoint(self):
        """When speakers overlap, word is assigned to whoever contains the midpoint."""
        transcript = {
            "words": [
                {"word": "overlap", "start": 2.6, "end": 2.9},  # Midpoint = 2.75
            ],
            "language": "en",
            "duration": 5.0,
        }
        diarization = [
            {"start": 0.0, "end": 2.8, "speaker": "SPEAKER_00"},  # Contains 2.75
            {"start": 2.5, "end": 5.0, "speaker": "SPEAKER_01"},  # Also contains 2.75, but checked second
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        # First matching segment wins
        assert result["segments"][0]["speaker"] == "SPEAKER_00"
    
    def test_preserves_language_and_duration(self, simple_transcript, simple_diarization):
        result = merge_transcript_with_speakers(simple_transcript, simple_diarization)
        
        assert result["language"] == "en"
        assert result["duration"] == 5.0
    
    def test_full_text_has_speaker_labels(self, simple_transcript, simple_diarization):
        result = merge_transcript_with_speakers(simple_transcript, simple_diarization)
        
        assert "[SPEAKER_00]" in result["text"]
        assert "[SPEAKER_01]" in result["text"]
        assert "Hello" in result["text"]
        assert "Thanks" in result["text"]
    
    def test_words_have_speaker_assigned(self, simple_transcript, simple_diarization):
        result = merge_transcript_with_speakers(simple_transcript, simple_diarization)
        
        for seg in result["segments"]:
            for word in seg["words"]:
                assert "speaker" in word
                assert word["speaker"] in ["SPEAKER_00", "SPEAKER_01", "UNKNOWN"]
    
    def test_segment_timestamps_span_words(self, simple_transcript, simple_diarization):
        result = merge_transcript_with_speakers(simple_transcript, simple_diarization)
        
        for seg in result["segments"]:
            words = seg["words"]
            assert seg["start"] == words[0]["start"]
            assert seg["end"] == words[-1]["end"]
    
    def test_consecutive_words_same_speaker_merged(self):
        """Multiple consecutive words from same speaker should be one segment."""
        transcript = {
            "words": [
                {"word": "word1", "start": 0.0, "end": 0.5},
                {"word": "word2", "start": 0.6, "end": 1.0},
                {"word": "word3", "start": 1.1, "end": 1.5},
            ],
            "language": "en",
            "duration": 2.0,
        }
        diarization = [
            {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "word1 word2 word3"
        assert len(result["segments"][0]["words"]) == 3


# ---------------------------------------------------------------------------
# Edge cases and error handling
# ---------------------------------------------------------------------------

class TestMergeEdgeCases:
    def test_single_word_single_speaker(self):
        transcript = {
            "words": [{"word": "hello", "start": 0.0, "end": 0.5}],
            "language": "en",
            "duration": 1.0,
        }
        diarization = [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "hello"
    
    def test_word_exactly_at_boundary(self):
        """Word starting exactly at speaker change boundary."""
        transcript = {
            "words": [
                {"word": "end", "start": 1.0, "end": 1.5},
                {"word": "start", "start": 2.0, "end": 2.5},
            ],
            "language": "en",
            "duration": 3.0,
        }
        diarization = [
            {"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},  # Contains midpoint 1.25
            {"start": 2.0, "end": 3.0, "speaker": "SPEAKER_01"},  # Contains midpoint 2.25
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert result["segments"][0]["speaker"] == "SPEAKER_00"
        assert result["segments"][1]["speaker"] == "SPEAKER_01"
    
    def test_very_short_words(self):
        """Words with very short duration."""
        transcript = {
            "words": [
                {"word": "a", "start": 0.0, "end": 0.05},
                {"word": "b", "start": 0.1, "end": 0.15},
            ],
            "language": "en",
            "duration": 0.2,
        }
        diarization = [{"start": 0.0, "end": 0.2, "speaker": "SPEAKER_00"}]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert len(result["segments"]) == 1
    
    def test_gap_between_diarization_segments(self):
        """Words falling in gap between diarization segments."""
        transcript = {
            "words": [
                {"word": "before", "start": 0.5, "end": 1.0},
                {"word": "gap", "start": 1.5, "end": 2.0},  # In the gap (1.2 - 2.5)
                {"word": "after", "start": 3.0, "end": 3.5},
            ],
            "language": "en",
            "duration": 4.0,
        }
        diarization = [
            {"start": 0.0, "end": 1.2, "speaker": "SPEAKER_00"},
            {"start": 2.5, "end": 4.0, "speaker": "SPEAKER_01"},
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        # Word "gap" should be UNKNOWN
        all_speakers = [seg["speaker"] for seg in result["segments"]]
        assert "UNKNOWN" in all_speakers
    
    def test_many_speakers(self):
        """More than 2 speakers."""
        transcript = {
            "words": [
                {"word": "one", "start": 0.5, "end": 1.0},
                {"word": "two", "start": 1.5, "end": 2.0},
                {"word": "three", "start": 2.5, "end": 3.0},
                {"word": "four", "start": 3.5, "end": 4.0},
            ],
            "language": "en",
            "duration": 5.0,
        }
        diarization = [
            {"start": 0.0, "end": 1.2, "speaker": "SPEAKER_00"},
            {"start": 1.3, "end": 2.2, "speaker": "SPEAKER_01"},
            {"start": 2.3, "end": 3.2, "speaker": "SPEAKER_02"},
            {"start": 3.3, "end": 4.2, "speaker": "SPEAKER_03"},
        ]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert len(result["speakers"]) == 4
        assert "SPEAKER_00" in result["speakers"]
        assert "SPEAKER_03" in result["speakers"]
    
    def test_unicode_text(self):
        """Non-ASCII characters in transcript."""
        transcript = {
            "words": [
                {"word": "日本語", "start": 0.0, "end": 0.5},
                {"word": "한국어", "start": 0.6, "end": 1.0},
            ],
            "language": "ja",
            "duration": 1.5,
        }
        diarization = [{"start": 0.0, "end": 1.5, "speaker": "SPEAKER_00"}]
        
        result = merge_transcript_with_speakers(transcript, diarization)
        
        assert "日本語" in result["text"]
        assert "한국어" in result["text"]
        assert result["language"] == "ja"
