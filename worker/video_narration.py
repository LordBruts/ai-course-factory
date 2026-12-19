"""Narration for a video job: one clip per narrated deck entry, plus word transcripts.

Mirrors `synthesize_all` in app.py, with three differences the video pipeline needs:

- every clip gets a word-level transcript in Scribe's shape (`transcripts/audio_NN.json`)
  and its duration goes into `durations.json`, which is what `storyboard/build.py` reads;
- `None` entries are skipped: reference pages the video never voices cost nothing;
- transcripts come from ElevenLabs Scribe when asked, and fall back to the timings the
  TTS engine returned when Scribe is unavailable. The result says which, so QA can say
  whether its narration check was independent of the voice.

All clips use ONE provider. An ElevenLabs failure on any clip re-voices the whole set
with edge-tts, because a voice change halfway through a video is worse than either voice.
The voice, Scribe, duration probe and quota check are injectable so tests spend nothing.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import edge_tts
import httpx

from alignment import fold_characters_to_words
from app import (ELEVENLABS_API_KEY, ELEVENLABS_BASE, ELEVENLABS_MODEL_ID, ELEVENLABS_VOICE_ID,
                 MAX_TTS_CHARS, TTS_VOICE, TTSFallback, elevenlabs_remaining, spoken)
from transcripts import restore_punctuation, words_to_transcript

__all__ = ["BudgetExceeded", "TTSFallback", "synthesize_sections"]

SCRIBE_URL = ELEVENLABS_BASE + "/speech-to-text"


class BudgetExceeded(RuntimeError):
    """The narration is over MAX_TTS_CHARS. Raised before any character is spent."""


def _eleven(text: str, out: Path) -> List[Dict[str, Any]]:
    try:
        r = httpx.post(
            "%s/text-to-speech/%s/with-timestamps?output_format=mp3_44100_128" % (ELEVENLABS_BASE, ELEVENLABS_VOICE_ID),
            headers={"xi-api-key": ELEVENLABS_API_KEY, "Content-Type": "application/json"},
            json={"text": text, "model_id": ELEVENLABS_MODEL_ID},
            timeout=180.0,
        )
    except Exception as exc:  # noqa: BLE001
        raise TTSFallback("network_error:%s" % type(exc).__name__) from exc
    if r.status_code in (401, 403):
        raise TTSFallback("auth_failed:%d" % r.status_code)
    if r.status_code == 402:
        raise TTSFallback("quota_exceeded")
    if r.status_code >= 400:
        raise TTSFallback("http_%d:%s" % (r.status_code, r.text[:200]))
    body = r.json()
    tmp = out.with_suffix(".part")
    tmp.write_bytes(base64.b64decode(body["audio_base64"]))
    os.replace(tmp, out)
    a = body.get("alignment") or {}
    return fold_characters_to_words(a.get("characters", []), a.get("character_start_times_seconds", []),
                                    a.get("character_end_times_seconds", []))


def _edge(text: str, out: Path) -> List[Dict[str, Any]]:
    async def run() -> List[Dict[str, Any]]:
        words: List[Dict[str, Any]] = []
        comm = edge_tts.Communicate(text, TTS_VOICE, boundary="WordBoundary")
        with open(out, "wb") as fh:
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    fh.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    start = chunk["offset"] / 1e7  # 100-ns ticks
                    words.append({"text": chunk["text"], "start": start, "end": start + chunk["duration"] / 1e7})
        return words
    return asyncio.run(run())


def default_tts(provider: str, text: str, out: Path) -> List[Dict[str, Any]]:
    return _eleven(text, out) if provider == "elevenlabs" else _edge(text, out)


def default_scribe(path: Path) -> Dict[str, Any]:
    with open(path, "rb") as fh:
        r = httpx.post(SCRIBE_URL, headers={"xi-api-key": ELEVENLABS_API_KEY},
                       files={"file": (path.name, fh, "audio/mpeg")},
                       data={"model_id": "scribe_v1", "timestamps_granularity": "word", "language_code": "en"},
                       timeout=600.0)
    if r.status_code != 200:
        raise RuntimeError("Scribe returned %d: %s" % (r.status_code, r.text[:300]))
    return r.json()


def default_probe(path: Path) -> Optional[float]:
    vp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "video-production", "editing")
    if vp not in sys.path:
        sys.path.insert(0, vp)
    from audio_probe import mp3_duration
    return mp3_duration(str(path))


def default_eleven_ready(chars: int) -> Optional[str]:
    """None when ElevenLabs can take the job, else the reason it cannot."""
    if not ELEVENLABS_API_KEY:
        return "no_api_key"
    left = elevenlabs_remaining()
    if left is not None and left < chars:
        return "insufficient_quota:%d_left_%d_needed" % (left, chars)
    return None


def synthesize_sections(texts: List[Optional[str]], out_dir: Path, provider: str, transcribe: bool, *,
                        tts: Optional[Callable] = None, scribe: Optional[Callable] = None,
                        probe: Optional[Callable] = None,
                        eleven_ready: Optional[Callable] = None) -> Dict[str, Any]:
    tts = tts or default_tts
    scribe = scribe or default_scribe
    probe = probe or default_probe
    eleven_ready = eleven_ready or default_eleven_ready
    out_dir = Path(out_dir)
    (out_dir / "transcripts").mkdir(parents=True, exist_ok=True)

    plan = [(i, spoken(t)) for i, t in enumerate(texts) if t is not None]
    total = sum(len(t) for _, t in plan)
    if total > MAX_TTS_CHARS:
        raise BudgetExceeded(
            "narration is %d characters, over MAX_TTS_CHARS=%d -- refusing to synthesize. "
            "No TTS characters were spent." % (total, MAX_TTS_CHARS))

    def voice(p: str, i: int, text: str) -> List[Dict[str, Any]]:
        # edge-tts word events have no punctuation; the storyboard splits sentences on it.
        return restore_punctuation(tts(p, text, out_dir / ("audio_%02d.mp3" % i)), text)

    def voice_all(p: str) -> Dict[int, List[Dict[str, Any]]]:
        return {i: voice(p, i, text) for i, text in plan}

    used, reason, charged, timings = "edge", None, 0, None
    if provider == "elevenlabs":
        reason = eleven_ready(total)
        if reason is None:
            timings = {}
            try:
                for i, text in plan:
                    timings[i] = voice("elevenlabs", i, text)
                    charged += len(text)
                used = "elevenlabs"
            except TTSFallback as exc:
                reason, timings = str(exc), None
    if timings is None:
        timings = voice_all("edge")

    durations: Dict[str, float] = {}
    source, scribe_reason = ("scribe" if transcribe else "tts_timings"), None
    for i, _ in plan:
        audio = out_dir / ("audio_%02d.mp3" % i)
        words = timings[i]
        try:
            seconds = float(probe(audio))
        except Exception:  # noqa: BLE001 - an unreadable header still has its word timings
            seconds = words[-1]["end"] if words else 0.0
        durations[str(i)] = round(seconds, 3)
        transcript = None
        if source == "scribe":
            try:
                transcript = scribe(audio)
            except Exception as exc:  # noqa: BLE001 - Scribe is a check, not a dependency
                source, scribe_reason = "tts_timings", str(exc)[:300]
        if transcript is None:
            transcript = words_to_transcript(words, durations[str(i)])
        (out_dir / "transcripts" / ("audio_%02d.json" % i)).write_text(json.dumps(transcript))

    if source == "tts_timings" and scribe_reason:
        # Earlier clips may already hold Scribe output; make the set consistent.
        for i, _ in plan:
            (out_dir / "transcripts" / ("audio_%02d.json" % i)).write_text(
                json.dumps(words_to_transcript(timings[i], durations[str(i)])))
    (out_dir / "durations.json").write_text(json.dumps(durations))
    return {"tts_provider": used, "tts_fallback_reason": reason, "tts_characters_charged": charged,
            "transcript_source": source, "transcript_fallback_reason": scribe_reason}
