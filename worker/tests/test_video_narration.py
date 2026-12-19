"""Narration for video jobs. No network, no TTS spend: the voice and Scribe calls
are injected fakes, so these run anywhere the worker's dependencies are installed.

    python -m unittest discover -s worker/tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("JOBS_ROOT", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import video_narration as vn  # noqa: E402


def timings(text):
    t, out = 0.0, []
    for w in text.split():
        out.append({"text": w, "start": t, "end": t + 0.3})
        t += 0.4
    return out


class FakeTTS:
    """Records every call; fails ElevenLabs on the Nth clip when told to."""

    def __init__(self, fail_eleven_on=None):
        self.calls = []
        self.fail_eleven_on = fail_eleven_on

    def __call__(self, provider, text, out):
        self.calls.append((provider, text))
        n = sum(1 for p, _ in self.calls if p == "elevenlabs")
        if provider == "elevenlabs" and self.fail_eleven_on == n:
            raise vn.TTSFallback("quota_exceeded")
        Path(out).write_bytes(b"ID3fake-" + provider.encode())
        return timings(text)


def probe(path):
    return 2.5


class Narration(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def run_it(self, texts, provider="elevenlabs", transcribe=False, tts=None, scribe=None):
        return vn.synthesize_sections(texts, self.dir, provider, transcribe,
                                      tts=tts or FakeTTS(), scribe=scribe, probe=probe,
                                      eleven_ready=lambda chars: None)

    def test_budget_refused_before_spend(self):
        tts = FakeTTS()
        with self.assertRaises(vn.BudgetExceeded):
            self.run_it(["word " * 700, "more " * 100], tts=tts)
        self.assertEqual(tts.calls, [])

    def test_markers_not_counted_or_spoken(self):
        tts = FakeTTS()
        self.run_it(["AI helps [1]. Radiographers decide [2, 3]."], tts=tts)
        self.assertEqual(tts.calls[0][1], "AI helps. Radiographers decide.")

    def test_quota_failure_revoices_everything_with_edge(self):
        tts = FakeTTS(fail_eleven_on=3)
        out = self.run_it(["one two"] * 6, tts=tts)
        self.assertEqual(out["tts_provider"], "edge")
        self.assertEqual(out["tts_fallback_reason"], "quota_exceeded")
        self.assertEqual([p for p, _ in tts.calls].count("edge"), 6)
        for i in range(6):
            self.assertTrue((self.dir / ("audio_%02d.mp3" % i)).read_bytes().endswith(b"edge"))
        self.assertEqual(out["tts_characters_charged"], len("one two") * 2)

    def test_files_and_indices(self):
        out = self.run_it(["a b", "c d", "e f"])
        self.assertEqual(out["tts_provider"], "elevenlabs")
        for i in range(3):
            self.assertTrue((self.dir / ("audio_%02d.mp3" % i)).exists())
            self.assertTrue((self.dir / "transcripts" / ("audio_%02d.json" % i)).exists())
        self.assertEqual(json.loads((self.dir / "durations.json").read_text()), {"0": 2.5, "1": 2.5, "2": 2.5})

    def test_none_entries_are_skipped(self):
        tts = FakeTTS()
        self.run_it(["a b", None, "c d"], tts=tts)
        self.assertEqual(len(tts.calls), 2)
        self.assertFalse((self.dir / "audio_01.mp3").exists())
        self.assertEqual(set(json.loads((self.dir / "durations.json").read_text())), {"0", "2"})

    def test_scribe_off_uses_tts_timings(self):
        out = self.run_it(["a b"], transcribe=False)
        self.assertEqual(out["transcript_source"], "tts_timings")
        t = json.loads((self.dir / "transcripts" / "audio_00.json").read_text())
        self.assertEqual(t["transcription_id"], "tts-timings")

    def test_tts_timings_get_punctuation_back(self):
        def bare(provider, text, out):
            Path(out).write_bytes(b"ID3")
            return [{"text": w.strip(".,!?"), "start": i * 0.4, "end": i * 0.4 + 0.3} for i, w in enumerate(text.split())]
        self.run_it(["Triage reorders the list. It does not report."], provider="edge", tts=bare)
        t = json.loads((self.dir / "transcripts" / "audio_00.json").read_text())
        self.assertEqual(t["text"], "Triage reorders the list. It does not report.")

    def test_scribe_used_when_on(self):
        scribe = lambda path: {"text": "a b", "words": [{"text": "a", "start": 0, "end": 1, "type": "word"}],
                               "transcription_id": "scribe-1"}
        out = self.run_it(["a b"], transcribe=True, scribe=scribe)
        self.assertEqual(out["transcript_source"], "scribe")
        t = json.loads((self.dir / "transcripts" / "audio_00.json").read_text())
        self.assertEqual(t["transcription_id"], "scribe-1")

    def test_scribe_failure_falls_back(self):
        def scribe(path):
            raise RuntimeError("scribe down")
        out = self.run_it(["a b", "c d"], transcribe=True, scribe=scribe)
        self.assertEqual(out["transcript_source"], "tts_timings")
        self.assertIn("scribe down", out["transcript_fallback_reason"])

    def test_edge_requested_never_calls_elevenlabs(self):
        tts = FakeTTS()
        out = self.run_it(["a b"], provider="edge", tts=tts)
        self.assertEqual([p for p, _ in tts.calls], ["edge"])
        self.assertEqual((out["tts_provider"], out["tts_characters_charged"]), ("edge", 0))


if __name__ == "__main__":
    unittest.main()
