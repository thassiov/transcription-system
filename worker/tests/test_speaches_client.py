"""Tests for Speaches client."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from worker.speaches_client import (
    SpeachesClient,
    SpeachesError,
    merge_transcript_with_speakers,
)


class TestSpeachesClientInit:
    """Test SpeachesClient initialization."""

    def test_init_defaults(self):
        """Test default initialization."""
        client = SpeachesClient("http://localhost:8000")
        assert client.base_url == "http://localhost:8000"
        assert client.model == "Systran/faster-whisper-small"
        assert client.timeout == 3600
        assert client._client is None

    def test_init_custom_params(self):
        """Test initialization with custom parameters."""
        client = SpeachesClient(
            base_url="http://speaches:9000/",
            model="openai/whisper-large-v3",
            timeout=7200,
        )
        assert client.base_url == "http://speaches:9000"  # Trailing slash stripped
        assert client.model == "openai/whisper-large-v3"
        assert client.timeout == 7200


class TestSpeachesClientHealth:
    """Test health check functionality."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_check_health_success(self, client):
        """Test health check returns True when healthy."""
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.return_value = mock_response
            mock_get_client.return_value = mock_http

            result = await client.check_health()
            assert result is True
            mock_http.get.assert_called_once_with("http://localhost:8000/health")

    @pytest.mark.asyncio
    async def test_check_health_failure(self, client):
        """Test health check returns False when unhealthy."""
        mock_response = MagicMock()
        mock_response.status_code = 500

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.return_value = mock_response
            mock_get_client.return_value = mock_http

            result = await client.check_health()
            assert result is False

    @pytest.mark.asyncio
    async def test_check_health_connection_error(self, client):
        """Test health check returns False on connection error."""
        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.side_effect = httpx.ConnectError("Connection refused")
            mock_get_client.return_value = mock_http

            result = await client.check_health()
            assert result is False


class TestSpeachesClientInitStatus:
    """Test initialization status checking."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_get_init_status_ready(self, client):
        """Test status when server is ready."""
        health_response = MagicMock()
        health_response.status_code = 200

        status_response = MagicMock()
        status_response.status_code = 200
        status_response.json.return_value = {
            "is_downloading": False,
            "current_model": None,
        }

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.side_effect = [health_response, status_response]
            mock_get_client.return_value = mock_http

            result = await client.get_init_status()
            assert result["status"] == "ready"
            assert "message" in result

    @pytest.mark.asyncio
    async def test_get_init_status_downloading(self, client):
        """Test status when models are being downloaded."""
        health_response = MagicMock()
        health_response.status_code = 200

        status_response = MagicMock()
        status_response.status_code = 200
        status_response.json.return_value = {
            "is_downloading": True,
            "current_model": "Systran/faster-whisper-small",
            "progress": {
                "percent": 45,
                "files_done": 2,
                "files_total": 5,
            },
        }

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.side_effect = [health_response, status_response]
            mock_get_client.return_value = mock_http

            result = await client.get_init_status()
            assert result["status"] == "initializing"
            assert result["download"]["is_downloading"] is True
            assert result["download"]["current_model"] == "Systran/faster-whisper-small"

    @pytest.mark.asyncio
    async def test_get_init_status_server_down(self, client):
        """Test status when server is not responding."""
        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.get.side_effect = httpx.ConnectError("Connection refused")
            mock_get_client.return_value = mock_http

            result = await client.get_init_status()
            assert result["status"] == "unavailable"


class TestSpeachesClientTranscribe:
    """Test transcription functionality."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_transcribe_success(self, client, tmp_path):
        """Test successful transcription."""
        # Create a test audio file
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {
            "text": "Hello world",
            "segments": [{"id": 0, "text": "Hello world", "start": 0, "end": 1}],
            "words": [
                {"word": "Hello", "start": 0, "end": 0.5},
                {"word": "world", "start": 0.5, "end": 1},
            ],
            "language": "en",
            "duration": 1.0,
        }

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post.return_value = mock_response
            mock_get_client.return_value = mock_http

            result = await client.transcribe(audio_file)

            assert result["text"] == "Hello world"
            assert len(result["words"]) == 2
            assert result["language"] == "en"

    @pytest.mark.asyncio
    async def test_transcribe_with_language(self, client, tmp_path):
        """Test transcription with specific language."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"text": "Bonjour", "language": "fr"}

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post.return_value = mock_response
            mock_get_client.return_value = mock_http

            result = await client.transcribe(audio_file, language="fr")

            # Check that language was passed in the request
            call_kwargs = mock_http.post.call_args[1]
            assert call_kwargs["data"]["language"] == "fr"

    @pytest.mark.asyncio
    async def test_transcribe_http_error(self, client, tmp_path):
        """Test transcription handles HTTP errors."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Server error", request=MagicMock(), response=mock_response
        )

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post.return_value = mock_response
            mock_get_client.return_value = mock_http

            with pytest.raises(SpeachesError, match="Transcription failed"):
                await client.transcribe(audio_file)


class TestSpeachesClientTranscribeStreaming:
    """Test streaming transcription functionality."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_transcribe_streaming_with_progress(self, client, tmp_path):
        """Test streaming transcription with progress callback."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        # Track progress calls
        progress_calls = []

        async def progress_callback(segment_idx, total, end_time):
            progress_calls.append((segment_idx, total, end_time))

        # Mock SSE response
        sse_lines = [
            'data: {"type": "transcript.segment", "index": 0, "total": 2, "segment": {"id": 0, "text": "Hello", "start": 0, "end": 0.5, "words": []}}',
            'data: {"type": "transcript.segment", "index": 1, "total": 2, "segment": {"id": 1, "text": "world", "start": 0.5, "end": 1.0, "words": []}}',
            'data: {"type": "transcript.done", "text": "Hello world", "language": "en", "duration": 1.0}',
        ]

        async def mock_aiter_lines():
            for line in sse_lines:
                yield line

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.aiter_lines = mock_aiter_lines

        # Create a proper async context manager for stream()
        class MockStreamCM:
            async def __aenter__(self):
                return mock_response

            async def __aexit__(self, *args):
                pass

        with patch.object(client, "_get_client") as mock_get_client:
            # Use MagicMock (not AsyncMock) so .stream() returns the CM directly
            mock_http = MagicMock()
            mock_http.stream.return_value = MockStreamCM()
            mock_get_client.return_value = mock_http

            result = await client.transcribe_streaming(
                audio_file, progress_callback=progress_callback
            )

            # Check progress was called
            assert len(progress_calls) == 2
            assert progress_calls[0] == (0, 2, 0.5)
            assert progress_calls[1] == (1, 2, 1.0)

            # Check result
            assert result["text"] == "Hello world"
            assert result["language"] == "en"


class TestSpeachesClientDiarize:
    """Test diarization functionality."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_diarize_success(self, client, tmp_path):
        """Test successful diarization."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {
            "segments": [
                {"start": 0, "end": 2, "speaker": "SPEAKER_00"},
                {"start": 2, "end": 4, "speaker": "SPEAKER_01"},
            ]
        }

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post.return_value = mock_response
            mock_get_client.return_value = mock_http

            result = await client.diarize(audio_file)

            assert len(result) == 2
            assert result[0]["speaker"] == "SPEAKER_00"
            assert result[1]["speaker"] == "SPEAKER_01"

    @pytest.mark.asyncio
    async def test_diarize_http_error(self, client, tmp_path):
        """Test diarization handles HTTP errors."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Server error", request=MagicMock(), response=mock_response
        )

        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post.return_value = mock_response
            mock_get_client.return_value = mock_http

            with pytest.raises(SpeachesError, match="Diarization failed"):
                await client.diarize(audio_file)


class TestSpeachesClientDiarizeStreaming:
    """Test streaming diarization functionality."""

    @pytest.fixture
    def client(self):
        return SpeachesClient("http://localhost:8000")

    @pytest.mark.asyncio
    async def test_diarize_streaming_with_progress(self, client, tmp_path):
        """Test streaming diarization with progress callback."""
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        # Track progress calls
        progress_calls = []

        async def progress_callback(phase, status, percent):
            progress_calls.append((phase, status, percent))

        # Mock SSE response
        sse_lines = [
            'data: {"type": "diarization.phase", "phase": "segmentation", "status": "start", "percent": 0}',
            'data: {"type": "diarization.phase", "phase": "segmentation", "status": "complete", "percent": 25}',
            'data: {"type": "diarization.phase", "phase": "embedding", "status": "start", "percent": 25}',
            'data: {"type": "diarization.phase", "phase": "embedding", "status": "complete", "percent": 50}',
            'data: {"type": "diarization.done", "segments": [{"start": 0, "end": 2, "speaker": "SPEAKER_00"}]}',
        ]

        async def mock_aiter_lines():
            for line in sse_lines:
                yield line

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.aiter_lines = mock_aiter_lines

        # Create a proper async context manager for stream()
        class MockStreamCM:
            async def __aenter__(self):
                return mock_response

            async def __aexit__(self, *args):
                pass

        with patch.object(client, "_get_client") as mock_get_client:
            # Use MagicMock (not AsyncMock) so .stream() returns the CM directly
            mock_http = MagicMock()
            mock_http.stream.return_value = MockStreamCM()
            # _get_client is async, so wrap the mock
            mock_get_client.return_value = mock_http

            # Call the public diarize() method with a progress callback
            # This triggers streaming mode internally
            result = await client.diarize(audio_file, progress_callback=progress_callback)

            # Check progress was called for each phase event
            assert len(progress_calls) == 4
            assert progress_calls[0] == ("segmentation", "start", 0)
            assert progress_calls[1] == ("segmentation", "complete", 25)

            # Check result
            assert len(result) == 1
            assert result[0]["speaker"] == "SPEAKER_00"


class TestSpeachesClientClose:
    """Test client cleanup."""

    @pytest.mark.asyncio
    async def test_close_with_client(self):
        """Test closing the client when it has been used."""
        client = SpeachesClient("http://localhost:8000")

        # Create a mock client
        mock_http = AsyncMock()
        client._client = mock_http

        await client.close()

        mock_http.aclose.assert_called_once()
        assert client._client is None

    @pytest.mark.asyncio
    async def test_close_without_client(self):
        """Test closing when client was never created."""
        client = SpeachesClient("http://localhost:8000")

        # Should not raise
        await client.close()
        assert client._client is None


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

    @staticmethod
    def _merge(
        words: list[tuple[str, float, float]], segs: list[tuple[float, float, str]], **kw: float
    ) -> dict:
        transcript = {
            "text": " ".join(w[0] for w in words),
            "language": "en",
            "duration": 30.0,
            "words": [{"word": w, "start": a, "end": b} for w, a, b in words],
        }
        speaker_segments = [{"start": a, "end": b, "speaker": sp} for a, b, sp in segs]
        return merge_transcript_with_speakers(transcript, speaker_segments, **kw)

    def test_word_in_a_small_gap_between_segments_of_one_speaker_joins_that_speaker(self) -> None:
        """A pause between two segments of the same speaker must not split their sentence."""
        result = self._merge(
            [("we", 0.2, 0.5), ("destroy", 1.1, 1.2), ("that", 1.5, 1.8)],
            [(0.0, 1.0, "SPEAKER_02"), (1.3, 2.0, "SPEAKER_02")],
        )

        assert [w["speaker"] for w in result["words"]] == ["SPEAKER_02"] * 3
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "we destroy that"
        assert result["speakers"] == ["SPEAKER_02"]

    def test_word_in_a_gap_between_two_speakers_goes_to_the_nearer_one(self) -> None:
        segs = [(0.0, 1.0, "SPEAKER_00"), (1.6, 3.0, "SPEAKER_01")]

        near_first = self._merge([("a", 1.05, 1.15)], segs)
        near_second = self._merge([("b", 1.45, 1.55)], segs)

        assert near_first["words"][0]["speaker"] == "SPEAKER_00"
        assert near_second["words"][0]["speaker"] == "SPEAKER_01"

    def test_word_just_outside_the_first_and_last_segments_joins_them(self) -> None:
        segs = [(1.0, 2.0, "SPEAKER_00"), (3.0, 4.0, "SPEAKER_01")]

        result = self._merge([("before", 0.6, 0.8), ("after", 4.2, 4.4)], segs)

        assert result["words"][0]["speaker"] == "SPEAKER_00"
        assert result["words"][1]["speaker"] == "SPEAKER_01"

    def test_word_far_from_any_segment_stays_unknown(self) -> None:
        result = self._merge([("far", 8.0, 8.5)], [(0.0, 1.0, "SPEAKER_00")])

        assert result["words"][0]["speaker"] == "UNKNOWN"

    def test_max_gap_zero_keeps_the_strict_behaviour(self) -> None:
        result = self._merge([("gap", 1.1, 1.2)], [(0.0, 1.0, "SPEAKER_00")], max_gap=0.0)

        assert result["words"][0]["speaker"] == "UNKNOWN"

    def test_overlapping_segments_pick_the_speaker_who_overlaps_the_word_most(self) -> None:
        segs = [(0.0, 2.0, "SPEAKER_00"), (1.2, 4.0, "SPEAKER_01")]

        # The word spans 1.6 to 2.4, so it overlaps SPEAKER_01 for the whole word and SPEAKER_00 for 0.4 s.
        result = self._merge([("both", 1.6, 2.4)], segs)

        assert result["words"][0]["speaker"] == "SPEAKER_01"

    def test_stray_words_do_not_split_a_turn_into_many_lines(self) -> None:
        """The case seen in a real meeting: single UNKNOWN words between one speaker's segments."""
        words = [
            ("that", 0.1, 0.4),
            ("we", 1.05, 1.2),
            ("destroy", 1.4, 1.8),
            ("that", 2.5, 2.8),
            ("letter", 3.05, 3.4),
        ]
        segs = [(0.0, 1.0, "SPEAKER_02"), (1.3, 2.4, "SPEAKER_02"), (2.6, 3.0, "SPEAKER_02")]

        result = self._merge(words, segs)

        assert len(result["segments"]) == 1
        assert "UNKNOWN" not in result["speakers"]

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
