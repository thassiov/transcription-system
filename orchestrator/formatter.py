"""
Format transcription results into various output formats
"""

import json
from pathlib import Path
from typing import List, Dict, Any
import logging

logger = logging.getLogger(__name__)


def format_timestamp_srt(seconds: float) -> str:
    """Convert seconds to SRT timestamp format (HH:MM:SS,mmm)"""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def format_timestamp_vtt(seconds: float) -> str:
    """Convert seconds to VTT timestamp format (HH:MM:SS.mmm)"""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def to_json(result: dict, pretty: bool = True) -> str:
    """Convert result to JSON string"""
    indent = 2 if pretty else None
    return json.dumps(result, indent=indent, ensure_ascii=False)


def to_srt(result: dict, include_speakers: bool = True) -> str:
    """
    Convert result to SRT subtitle format
    
    Format:
    1
    00:00:00,000 --> 00:00:04,500
    [SPEAKER_01] Hello, how are you?
    """
    segments = result.get("segments", [])
    lines = []
    
    for i, seg in enumerate(segments, 1):
        start = format_timestamp_srt(seg["start"])
        end = format_timestamp_srt(seg["end"])
        text = seg["text"].strip()
        
        if include_speakers and "speaker" in seg:
            text = f"[{seg['speaker']}] {text}"
        
        lines.append(f"{i}")
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")  # Empty line between entries
    
    return "\n".join(lines)


def to_vtt(result: dict, include_speakers: bool = True) -> str:
    """
    Convert result to WebVTT subtitle format
    
    Format:
    WEBVTT
    
    00:00:00.000 --> 00:00:04.500
    <v SPEAKER_01>Hello, how are you?
    """
    segments = result.get("segments", [])
    lines = ["WEBVTT", ""]
    
    for seg in segments:
        start = format_timestamp_vtt(seg["start"])
        end = format_timestamp_vtt(seg["end"])
        text = seg["text"].strip()
        
        if include_speakers and "speaker" in seg:
            # VTT voice span format
            text = f"<v {seg['speaker']}>{text}"
        
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")
    
    return "\n".join(lines)


def to_txt(result: dict, include_speakers: bool = True, include_timestamps: bool = False) -> str:
    """
    Convert result to plain text
    
    Format with speakers:
    [SPEAKER_01] Hello, how are you?
    [SPEAKER_02] I'm doing great, thanks!
    
    Format with timestamps:
    [00:00:00] [SPEAKER_01] Hello, how are you?
    """
    segments = result.get("segments", [])
    lines = []
    
    # Add metadata header
    lines.append(f"# Transcription")
    lines.append(f"# Duration: {result.get('duration', 0):.1f}s")
    lines.append(f"# Language: {result.get('language', 'unknown')}")
    if result.get('speakers'):
        lines.append(f"# Speakers: {', '.join(result['speakers'])}")
    lines.append("")
    
    current_speaker = None
    
    for seg in segments:
        text = seg["text"].strip()
        speaker = seg.get("speaker")
        
        parts = []
        
        if include_timestamps:
            mins = int(seg["start"] // 60)
            secs = int(seg["start"] % 60)
            parts.append(f"[{mins:02d}:{secs:02d}]")
        
        if include_speakers and speaker:
            # Only show speaker when it changes
            if speaker != current_speaker:
                parts.append(f"[{speaker}]")
                current_speaker = speaker
        
        parts.append(text)
        lines.append(" ".join(parts))
    
    return "\n".join(lines)


def to_markdown(result: dict) -> str:
    """
    Convert result to Markdown format with metadata
    """
    lines = []
    
    # Header
    lines.append("# Transcription")
    lines.append("")
    
    # Metadata table
    lines.append("| Property | Value |")
    lines.append("|----------|-------|")
    lines.append(f"| Duration | {result.get('duration', 0):.1f} seconds |")
    lines.append(f"| Language | {result.get('language', 'unknown')} |")
    lines.append(f"| Speakers | {len(result.get('speakers', []))} |")
    lines.append(f"| Processing Time | {result.get('processing_time', 0):.1f}s |")
    lines.append("")
    
    # Speakers list
    if result.get('speakers'):
        lines.append("## Speakers")
        for speaker in result['speakers']:
            lines.append(f"- {speaker}")
        lines.append("")
    
    # Transcript
    lines.append("## Transcript")
    lines.append("")
    
    current_speaker = None
    for seg in result.get("segments", []):
        speaker = seg.get("speaker")
        text = seg["text"].strip()
        
        if speaker and speaker != current_speaker:
            lines.append("")
            lines.append(f"**{speaker}:**")
            current_speaker = speaker
        
        timestamp = f"`{int(seg['start']//60):02d}:{int(seg['start']%60):02d}`"
        lines.append(f"{timestamp} {text}")
    
    return "\n".join(lines)


def save_all_formats(
    result: dict,
    base_path: str,
    formats: List[str] = None
) -> Dict[str, str]:
    """
    Save transcription in multiple formats
    
    Args:
        result: Transcription result dict
        base_path: Base file path (without extension)
        formats: List of formats to save (json, srt, vtt, txt, md)
    
    Returns:
        Dict mapping format to saved file path
    """
    if formats is None:
        formats = ["json", "srt", "vtt", "txt"]
    
    base_path = Path(base_path)
    saved = {}
    
    format_functions = {
        "json": (to_json, ".json"),
        "srt": (to_srt, ".srt"),
        "vtt": (to_vtt, ".vtt"),
        "txt": (to_txt, ".txt"),
        "md": (to_markdown, ".md"),
    }
    
    for fmt in formats:
        if fmt not in format_functions:
            logger.warning(f"Unknown format: {fmt}")
            continue
        
        func, ext = format_functions[fmt]
        output_path = base_path.with_suffix(ext)
        
        try:
            content = func(result)
            output_path.write_text(content, encoding="utf-8")
            saved[fmt] = str(output_path)
            logger.info(f"Saved {fmt}: {output_path}")
        except Exception as e:
            logger.error(f"Failed to save {fmt}: {e}")
    
    return saved
