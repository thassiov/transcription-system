# Testing Strategy

## Overview

The transcription system requires two levels of testing:

1. **Unit tests** - Fast, mocked, run in CI without GPU
2. **Integration tests** - Real transcriptions, require GPU, validate quality

---

## Current State

### Unit Tests (`tests/`)

| File | Coverage |
|------|----------|
| `test_server.py` | HTTP endpoints, validation, concurrency (503), metrics |
| `test_client.py` | WhisperClient retry logic, timeouts, upload progress |
| `test_formatter.py` | Output format generation (JSON, SRT, TXT, etc.) |

**Limitations:** All tests mock `transcribe_audio()` - they don't test actual transcription quality.

---

## Integration Test Plan

### Test Categories

#### 1. Format Support

Verify all supported formats transcribe correctly.

| Format | Extension | Test File | Notes |
|--------|-----------|-----------|-------|
| MP3 | `.mp3` | `test_speech_en.mp3` | Common audio format |
| WAV | `.wav` | `test_speech_en.wav` | Uncompressed baseline |
| MP4 | `.mp4` | `test_video_en.mp4` | Video with audio track |
| MKV | `.mkv` | `test_video_en.mkv` | Matroska container |
| WebM | `.webm` | `test_video_en.webm` | Web video format |
| M4A | `.m4a` | `test_speech_en.m4a` | Apple audio format |
| OGG | `.ogg` | `test_speech_en.ogg` | Vorbis audio |
| FLAC | `.flac` | `test_speech_en.flac` | Lossless audio |
| AVI | `.avi` | `test_video_en.avi` | Legacy video format |
| MOV | `.mov` | `test_video_en.mov` | QuickTime format |

**Assertions:**
- Returns `success: true`
- `duration` matches expected (within 1s tolerance)
- `text` is not empty
- `segments` array has entries

#### 2. Duration Handling

Test files of various lengths to catch memory/timeout issues.

| Duration | Test File | Expected Behavior |
|----------|-----------|-------------------|
| 5 seconds | `test_5s.mp3` | Fast processing, < 10s |
| 30 seconds | `test_30s.mp3` | Normal processing |
| 5 minutes | `test_5min.mp3` | Medium file |
| 30 minutes | `test_30min.mp3` | Large file, watch VRAM |
| 2 hours | `test_2hr.mp3` | Stress test (optional) |

**Assertions:**
- All complete without timeout
- `realtime_factor` > 1.0 (faster than real-time on GPU)
- No OOM errors
- VRAM returns to baseline after processing

#### 3. Language Support

Test language detection and transcription accuracy.

| Language | Code | Test File | Expected Text (snippet) |
|----------|------|-----------|------------------------|
| English | `en` | `test_en.mp3` | "Hello, this is a test" |
| Portuguese | `pt` | `test_pt.mp3` | "Olá, isto é um teste" |
| Spanish | `es` | `test_es.mp3` | "Hola, esto es una prueba" |
| French | `fr` | `test_fr.mp3` | "Bonjour, ceci est un test" |
| German | `de` | `test_de.mp3` | "Hallo, das ist ein Test" |
| Japanese | `ja` | `test_ja.mp3` | "こんにちは、これはテストです" |
| Auto-detect | - | Mixed file | Correct language detected |

**Assertions:**
- `language` field matches expected
- `text` contains expected phrase (fuzzy match, Levenshtein distance < 5)
- Alignment works for supported languages

#### 4. Speaker Diarization

Test speaker identification accuracy.

| Scenario | Test File | Expected Speakers |
|----------|-----------|-------------------|
| Single speaker | `test_1speaker.mp3` | 1 speaker |
| Two speakers | `test_2speakers.mp3` | 2 speakers |
| Three speakers | `test_3speakers.mp3` | 3 speakers |
| Interview format | `test_interview.mp3` | 2 speakers, alternating |
| Meeting/overlap | `test_meeting.mp3` | 3+ speakers, some overlap |

**Assertions:**
- `speakers` array length matches expected (tolerance: +/- 1)
- Segments have `speaker` field assigned
- Speaker labels are consistent (same voice = same label)

#### 5. Edge Cases

Test boundary conditions and error handling.

| Case | Test File | Expected Behavior |
|------|-----------|-------------------|
| Silent audio | `test_silence.mp3` | Empty segments, success |
| Background noise only | `test_noise.mp3` | Empty or minimal segments |
| Very quiet speech | `test_quiet.mp3` | Transcription with low confidence |
| Loud/clipped audio | `test_loud.mp3` | Transcription succeeds |
| Music with lyrics | `test_music.mp3` | Lyrics transcribed (best effort) |
| Mixed speech + music | `test_speech_music.mp3` | Speech portions transcribed |
| Corrupted file | `test_corrupted.mp4` | Error returned, no crash |
| Empty file | `test_empty.mp3` | Error: "empty or corrupt" |
| Wrong extension | `test_audio.txt` | Error: "not allowed" |
| Truncated file | `test_truncated.mp4` | Error or partial result |

**Assertions:**
- Graceful error handling (no crashes, no hangs)
- Error messages are descriptive
- Server returns to `idle` state after error

#### 6. Mode Comparison

Compare `batch` vs `stt` modes.

| Mode | Test | Expected |
|------|------|----------|
| `batch` | Standard file | Full pipeline (align + diarize) |
| `stt` | Same file | Faster, no alignment, no diarization |

**Assertions:**
- STT mode is faster (lower `processing_time`)
- STT mode returns `aligned: false`, `diarized: false`
- Both modes produce valid `text` and `segments`

#### 7. Concurrency

Test the semaphore and 503 behavior.

| Test | Setup | Expected |
|------|-------|----------|
| Sequential requests | Send file, wait, send another | Both succeed |
| Concurrent requests | Send two files simultaneously | First succeeds, second gets 503 |
| Request during processing | Start long file, send another | 503 with current file info |
| Rapid requests | Send 10 files quickly | 1 succeeds, 9 get 503 |

**Assertions:**
- Never more than 1 concurrent transcription
- 503 response includes `current_file` and `state`
- Server remains stable after rejected requests

#### 8. Resource Management

Test VRAM and memory handling.

| Test | Setup | Expected |
|------|-------|----------|
| VRAM after single job | Check before/after | Returns to baseline |
| VRAM after 10 jobs | Process 10 files sequentially | No VRAM leak |
| Model TTL unload | Wait > TTL, check VRAM | Model unloaded, VRAM freed |
| OOM recovery | Force OOM (large batch) | Error logged, VRAM cleared, next job works |

**Assertions:**
- VRAM usage stable over multiple jobs
- Model unload happens after TTL expires
- OOM doesn't leave server in broken state

---

## Test Data Requirements

### Audio Samples Needed

Create or source test files:

```
test-data/
├── formats/
│   ├── speech_en.mp3
│   ├── speech_en.wav
│   ├── speech_en.m4a
│   ├── speech_en.ogg
│   ├── speech_en.flac
│   ├── video_en.mp4
│   ├── video_en.mkv
│   ├── video_en.webm
│   ├── video_en.avi
│   └── video_en.mov
├── durations/
│   ├── 5s.mp3
│   ├── 30s.mp3
│   ├── 5min.mp3
│   └── 30min.mp3
├── languages/
│   ├── en.mp3
│   ├── pt.mp3
│   ├── es.mp3
│   ├── fr.mp3
│   ├── de.mp3
│   └── ja.mp3
├── speakers/
│   ├── 1speaker.mp3
│   ├── 2speakers.mp3
│   ├── 3speakers.mp3
│   ├── interview.mp3
│   └── meeting.mp3
├── edge-cases/
│   ├── silence.mp3
│   ├── noise.mp3
│   ├── quiet.mp3
│   ├── loud.mp3
│   ├── music.mp3
│   ├── speech_music.mp3
│   ├── corrupted.mp4
│   ├── empty.mp3
│   └── truncated.mp4
└── expected/
    ├── en.txt          # Expected transcription text
    ├── pt.txt
    └── ...
```

### Sourcing Test Data

Options:
1. **Record custom samples** - Best for controlled testing
2. **LibriSpeech** - Public domain English audiobook recordings
3. **Common Voice** - Mozilla's multilingual speech dataset
4. **VoxConverse** - Speaker diarization benchmark data
5. **Synthetic TTS** - Generate using text-to-speech for predictable content

**Important:** Test data should be:
- Redistributable (public domain or permissive license)
- Small enough to commit to repo (or download script)
- Representative of real-world usage

---

## Test Execution

### Unit Tests (CI - No GPU)

```bash
# Run from repo root
pytest tests/ -v

# With coverage
pytest tests/ --cov=orchestrator --cov=whisper-server --cov-report=html
```

### Integration Tests (GPU Required)

```bash
# Run on gaming-pc with worker running
pytest tests/integration/ -v --worker-url=http://localhost:9000

# Slow tests (2hr file)
pytest tests/integration/ -v --worker-url=http://localhost:9000 --run-slow
```

### Smoke Test

Quick validation that worker is functional:

```bash
# Single file, should complete in < 60s
curl -X POST http://localhost:9000/transcribe \
  -F "file=@test-data/formats/speech_en.mp3" \
  | jq '.success, .duration, .language'
```

---

## Quality Metrics

### Transcription Accuracy

For known test files, measure:
- **Word Error Rate (WER)** - % of words incorrect
- **Character Error Rate (CER)** - % of characters incorrect

Target: WER < 10% for clear English speech with `small` model.

### Diarization Accuracy

- **Diarization Error Rate (DER)** - Incorrect speaker time %
- **Speaker Count Accuracy** - Did we detect the right number?

Target: Correct speaker count 90% of the time.

### Performance

- **Real-time Factor (RTF)** - Audio duration / processing time
- Target: RTF > 5x on GTX 1650 with `small` model

---

## Future Improvements

1. **Automated quality regression** - Track WER/DER over time
2. **Benchmark suite** - Standardized performance comparison
3. **Fuzz testing** - Random malformed inputs
4. **Load testing** - Sustained request patterns
5. **Multi-GPU support** - Test with multiple workers
