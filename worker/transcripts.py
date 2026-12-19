"""TTS word timings -> a transcript in ElevenLabs Scribe's shape.

The storyboard (`storyboard/build.py`) and the QA narration check read Scribe's JSON.
A video job normally transcribes each clip with Scribe; when Scribe is unavailable it
falls back to the timings the TTS engine itself returned, written in the same shape so
nothing downstream needs a second code path. `transcription_id` says which it was.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", s.lower())


def restore_punctuation(words: List[Dict[str, Any]], text: str, window: int = 6) -> List[Dict[str, Any]]:
    """Give TTS word timings back the punctuation of the text that was spoken.

    edge-tts WordBoundary events carry bare words ("finding It does"), and the storyboard
    splits narration into sentences on the punctuation Scribe would have kept. Each word is
    matched to the next spoken token within a short window; a word with no match keeps its
    own text, so a mismatch can cost punctuation but never timing.
    """
    tokens = text.split()
    pos, out = 0, []
    for w in words:
        key = _norm(w["text"])
        for j in range(pos, min(pos + window, len(tokens))):
            if key and _norm(tokens[j]) == key:
                w = {**w, "text": tokens[j]}
                pos = j + 1
                break
        out.append(w)
    return out


def words_to_transcript(words: List[Dict[str, Any]], duration: float) -> Dict[str, Any]:
    """`[{text, start, end}]` -> Scribe JSON, with a spacing entry between words."""
    out: List[Dict[str, Any]] = []
    for i, w in enumerate(words):
        if i:
            prev = words[i - 1]
            out.append({"text": " ", "start": prev["end"], "end": w["start"], "type": "spacing",
                        "speaker_id": "speaker_0", "logprob": 0.0})
        out.append({"text": w["text"], "start": w["start"], "end": w["end"], "type": "word",
                    "speaker_id": "speaker_0", "logprob": 0.0})
    return {
        "language_code": "eng",
        "language_probability": 1.0,
        "text": " ".join(w["text"] for w in words),
        "words": out,
        "transcription_id": "tts-timings",
        "audio_duration_secs": duration,
    }
