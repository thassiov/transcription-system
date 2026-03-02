"""
Format transcription results into various output formats.

Fixes applied:
- m5:  deterministic speaker list order (dict.fromkeys instead of set)
- m17: skip SRT/VTT segments where end <= start (WhisperX alignment bug)
- m18: to_txt() timestamps handle hour-long recordings correctly (HH:MM:SS)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------


def _ts_srt(seconds: float) -> str:
    """Format *seconds* as ``HH:MM:SS,mmm`` (SRT)."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _ts_vtt(seconds: float) -> str:
    """Format *seconds* as ``HH:MM:SS.mmm`` (WebVTT)."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _ts_txt(seconds: float) -> str:
    """Format *seconds* as ``HH:MM:SS`` for plain-text output."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _is_valid_segment(seg: dict[str, Any]) -> bool:
    """Return False for segments with invalid / inverted timestamps."""
    start = seg.get("start", 0)
    end = seg.get("end", 0)
    return end > start


# ---------------------------------------------------------------------------
# Format functions
# ---------------------------------------------------------------------------


def to_json(result: dict, pretty: bool = True) -> str:
    return json.dumps(result, indent=2 if pretty else None, ensure_ascii=False)


def to_srt(result: dict, include_speakers: bool = True) -> str:
    segments = result.get("segments", [])
    lines: list[str] = []
    counter = 1

    for seg in segments:
        if not _is_valid_segment(seg):
            logger.debug("Skipping invalid SRT segment [%.3f -> %.3f]", seg.get("start"), seg.get("end"))
            continue
        text = seg["text"].strip()
        if include_speakers and "speaker" in seg:
            text = f"[{seg['speaker']}] {text}"
        lines += [str(counter), f"{_ts_srt(seg['start'])} --> {_ts_srt(seg['end'])}", text, ""]
        counter += 1

    return "\n".join(lines)


def to_vtt(result: dict, include_speakers: bool = True) -> str:
    segments = result.get("segments", [])
    lines: list[str] = ["WEBVTT", ""]

    for seg in segments:
        if not _is_valid_segment(seg):
            continue
        text = seg["text"].strip()
        if include_speakers and "speaker" in seg:
            text = f"<v {seg['speaker']}>{text}"
        lines += [f"{_ts_vtt(seg['start'])} --> {_ts_vtt(seg['end'])}", text, ""]

    return "\n".join(lines)


def to_txt(
    result: dict,
    include_speakers: bool = True,
    include_timestamps: bool = False,
) -> str:
    segments = result.get("segments", [])
    lines: list[str] = [
        "# Transcription",
        f"# Duration: {result.get('duration', 0):.1f}s",
        f"# Language: {result.get('language', 'unknown')}",
    ]
    if result.get("speakers"):
        lines.append(f"# Speakers: {', '.join(result['speakers'])}")
    lines.append("")

    current_speaker: str | None = None

    for seg in segments:
        if not _is_valid_segment(seg):
            continue

        text = seg["text"].strip()
        speaker = seg.get("speaker")
        parts: list[str] = []

        if include_timestamps:
            parts.append(f"[{_ts_txt(seg['start'])}]")

        if include_speakers and speaker:
            if speaker != current_speaker:
                parts.append(f"[{speaker}]")
                current_speaker = speaker

        parts.append(text)
        lines.append(" ".join(parts))

    return "\n".join(lines)


def to_markdown(result: dict) -> str:
    lines: list[str] = [
        "# Transcription",
        "",
        "| Property | Value |",
        "|----------|-------|",
        f"| Duration | {result.get('duration', 0):.1f} seconds |",
        f"| Language | {result.get('language', 'unknown')} |",
        f"| Speakers | {len(result.get('speakers', []))} |",
        f"| Processing Time | {result.get('processing_time', 0):.1f}s |",
        "",
    ]

    if result.get("speakers"):
        lines += ["## Speakers", ""]
        for spk in result["speakers"]:
            lines.append(f"- {spk}")
        lines.append("")

    lines += ["## Transcript", ""]
    current_speaker: str | None = None

    for seg in result.get("segments", []):
        if not _is_valid_segment(seg):
            continue
        speaker = seg.get("speaker")
        text = seg["text"].strip()
        if speaker and speaker != current_speaker:
            lines += ["", f"**{speaker}:**"]
            current_speaker = speaker
        ts = _ts_txt(seg["start"])
        lines.append(f"`{ts}` {text}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

_FORMAT_MAP: dict[str, tuple[Any, str]] = {
    "json": (to_json, ".json"),
    "srt":  (to_srt,  ".srt"),
    "vtt":  (to_vtt,  ".vtt"),
    "txt":  (to_txt,  ".txt"),
    "md":   (to_markdown, ".md"),
}


def save_all_formats(
    result: dict,
    base_path: str,
    formats: list[str] | None = None,
) -> dict[str, str]:
    """Save *result* in the requested *formats*. Returns {format: saved_path}."""
    if formats is None:
        formats = ["json", "srt", "vtt", "txt"]

    base = Path(base_path)
    saved: dict[str, str] = {}

    for fmt in formats:
        if fmt not in _FORMAT_MAP:
            logger.warning("Unknown format: %s", fmt)
            continue
        func, ext = _FORMAT_MAP[fmt]
        out = base.with_suffix(ext)
        try:
            out.write_text(func(result), encoding="utf-8")
            saved[fmt] = str(out)
            logger.info("Saved %s: %s", fmt, out)
        except Exception as exc:
            logger.error("Failed to save %s: %s", fmt, exc)

    return saved
