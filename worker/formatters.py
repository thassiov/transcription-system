"""Generate output formats from transcript."""

from typing import Any


def generate_srt(transcript: dict[str, Any], include_speakers: bool = True) -> str:
    """Generate SRT subtitle format.

    Args:
        transcript: Transcription result with segments
        include_speakers: Include speaker labels in text

    Returns:
        SRT formatted string
    """
    lines: list[str] = []

    for i, seg in enumerate(transcript.get("segments", []), 1):
        start = seg.get("start", 0)
        end = seg.get("end", 0)

        # Skip invalid segments
        if end <= start:
            continue

        text = seg.get("text", "").strip()
        if not text:
            continue

        if include_speakers and seg.get("speaker"):
            text = f"[{seg['speaker']}] {text}"

        lines.append(str(i))
        lines.append(f"{_format_timestamp_srt(start)} --> {_format_timestamp_srt(end)}")
        lines.append(text)
        lines.append("")

    return "\n".join(lines)


def generate_vtt(transcript: dict[str, Any], include_speakers: bool = True) -> str:
    """Generate WebVTT subtitle format.

    Args:
        transcript: Transcription result with segments
        include_speakers: Include speaker labels in text

    Returns:
        VTT formatted string
    """
    lines: list[str] = ["WEBVTT", ""]

    for seg in transcript.get("segments", []):
        start = seg.get("start", 0)
        end = seg.get("end", 0)

        if end <= start:
            continue

        text = seg.get("text", "").strip()
        if not text:
            continue

        if include_speakers and seg.get("speaker"):
            text = f"<v {seg['speaker']}>{text}"

        lines.append(f"{_format_timestamp_vtt(start)} --> {_format_timestamp_vtt(end)}")
        lines.append(text)
        lines.append("")

    return "\n".join(lines)


def generate_txt(
    transcript: dict[str, Any],
    include_speakers: bool = True,
    include_timestamps: bool = True,
) -> str:
    """Generate plain text format with optional timestamps and speakers.

    Args:
        transcript: Transcription result with segments
        include_speakers: Include speaker labels
        include_timestamps: Include timestamps

    Returns:
        Plain text formatted string
    """
    # Header
    lines: list[str] = [
        "# Transcription",
        f"# Duration: {transcript.get('duration', 0):.1f}s",
        f"# Language: {transcript.get('language', 'unknown')}",
    ]

    if transcript.get("speakers"):
        lines.append(f"# Speakers: {', '.join(transcript['speakers'])}")

    lines.append("")

    current_speaker: str | None = None

    for seg in transcript.get("segments", []):
        start = seg.get("start", 0)
        end = seg.get("end", 0)

        if end <= start:
            continue

        text = seg.get("text", "").strip()
        if not text:
            continue

        speaker = seg.get("speaker")
        parts: list[str] = []

        if include_timestamps:
            parts.append(f"[{_format_timestamp_txt(start)}]")

        if include_speakers and speaker:
            if speaker != current_speaker:
                parts.append(f"[{speaker}]")
                current_speaker = speaker

        parts.append(text)
        lines.append(" ".join(parts))

    return "\n".join(lines)


def _format_timestamp_srt(seconds: float) -> str:
    """Format timestamp for SRT (HH:MM:SS,mmm)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _format_timestamp_vtt(seconds: float) -> str:
    """Format timestamp for VTT (HH:MM:SS.mmm)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _format_timestamp_txt(seconds: float) -> str:
    """Format timestamp for plain text (HH:MM:SS or MM:SS)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)

    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
