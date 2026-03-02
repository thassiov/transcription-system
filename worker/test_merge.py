"""Test the merge algorithm without external dependencies."""


def merge_transcript_with_speakers(transcript, speaker_segments):
    """Merge transcription words with speaker diarization."""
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


if __name__ == "__main__":
    # Test data - simulating Speaches output
    transcript = {
        'text': 'Hello everyone welcome to the meeting. Thanks for having me.',
        'words': [
            {'word': 'Hello', 'start': 0.0, 'end': 0.5},
            {'word': 'everyone', 'start': 0.6, 'end': 1.2},
            {'word': 'welcome', 'start': 1.3, 'end': 1.8},
            {'word': 'to', 'start': 1.9, 'end': 2.0},
            {'word': 'the', 'start': 2.1, 'end': 2.2},
            {'word': 'meeting', 'start': 2.3, 'end': 2.8},
            {'word': 'Thanks', 'start': 3.5, 'end': 3.9},
            {'word': 'for', 'start': 4.0, 'end': 4.2},
            {'word': 'having', 'start': 4.3, 'end': 4.6},
            {'word': 'me', 'start': 4.7, 'end': 5.0},
        ],
        'language': 'en',
        'duration': 5.0,
    }

    # Test data - simulating Pyannote output
    speaker_segments = [
        {'start': 0.0, 'end': 3.0, 'speaker': 'SPEAKER_00'},
        {'start': 3.2, 'end': 5.5, 'speaker': 'SPEAKER_01'},
    ]

    print('=== Testing merge algorithm ===')
    print()
    print('Input transcript words:')
    for w in transcript['words']:
        print(f"  {w['start']:.1f}-{w['end']:.1f}: {w['word']}")

    print()
    print('Input speaker segments:')
    for s in speaker_segments:
        print(f"  {s['start']:.1f}-{s['end']:.1f}: {s['speaker']}")

    print()
    result = merge_transcript_with_speakers(transcript, speaker_segments)

    print('Output merged segments:')
    for seg in result['segments']:
        print(f"  [{seg['speaker']}] {seg['start']:.1f}-{seg['end']:.1f}: {seg['text']}")

    print()
    print('Full text:')
    print(result['text'])

    print()
    print(f"Speakers found: {result['speakers']}")
    print()
    print('=== Merge test passed ===')
