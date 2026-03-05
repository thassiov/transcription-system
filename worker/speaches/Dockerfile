# Pre-patched Speaches image for transcription worker
#
# Based on speaches 0.9.0-rc.3, with patches applied at build time:
# 1. stt.py: Expose VAD parameters (vad_max_speech_duration_s, vad_min_silence_duration_ms)
# 2. whisper.py: Emit transcript.progress events during streaming
#
# This eliminates the need for runtime patching via mounted scripts.

FROM ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda-12.4.1

# Copy and run patch script (--chmod sets executable permission)
COPY --chmod=755 patches/speaches-vad-params.sh /tmp/patch.sh
RUN /tmp/patch.sh || true

# Clear pycache to ensure patched code is used
RUN find /home/ubuntu/speaches -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
