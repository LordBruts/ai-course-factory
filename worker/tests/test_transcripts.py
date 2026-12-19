"""TTS word timings -> Scribe-shaped transcript.

When Scribe is unavailable the video job falls back to the timings the TTS engine
returned. The storyboard and QA read Scribe's exact shape, so the adapter is tested
against a REAL cached Scribe file, not a hand-written one.

    python -m unittest discover -s worker/tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(ROOT / "video-production" / "storyboard"))

from transcripts import restore_punctuation, words_to_transcript  # noqa: E402

REAL = ROOT / "samples" / "source" / "transcripts" / "audio_01.json"
WORDS = [{"text": "AI", "start": 0.10, "end": 0.40},
         {"text": "reads", "start": 0.55, "end": 0.90},
         {"text": "films.", "start": 0.95, "end": 1.50}]


class WordsToTranscript(unittest.TestCase):
    def test_shape_matches_scribe(self):
        real = json.loads(REAL.read_text())
        out = words_to_transcript(WORDS, 1.8)
        self.assertEqual(set(out), set(real))
        self.assertEqual(out["transcription_id"], "tts-timings")
        self.assertEqual(out["audio_duration_secs"], 1.8)

    def test_spacing_inserted(self):
        w = words_to_transcript(WORDS, 1.8)["words"]
        self.assertEqual([x["type"] for x in w], ["word", "spacing", "word", "spacing", "word"])
        self.assertEqual((w[1]["start"], w[1]["end"]), (0.40, 0.55))
        self.assertEqual(w[3]["text"], " ")

    def test_text_joined(self):
        self.assertEqual(words_to_transcript(WORDS, 1.8)["text"], "AI reads films.")

    def test_empty_words(self):
        out = words_to_transcript([], 0.0)
        self.assertEqual((out["text"], out["words"]), ("", []))

    def test_storyboard_accepts_it(self):
        from build import load_transcripts
        with tempfile.TemporaryDirectory() as d:
            Path(d, "audio_00.json").write_text(json.dumps(words_to_transcript(WORDS, 1.8)))
            loaded = load_transcripts(d, 1)
        self.assertTrue(loaded)


class RestorePunctuation(unittest.TestCase):
    """edge-tts WordBoundary events carry bare words ("finding It does"); Scribe keeps the
    punctuation the storyboard splits sentences on. Restore it from the spoken text."""

    def test_punctuation_comes_back(self):
        words = [{"text": w, "start": i, "end": i + 0.5} for i, w in enumerate(["finding", "It", "does", "not"])]
        out = restore_punctuation(words, "an urgent finding. It does not!")
        self.assertEqual([w["text"] for w in out], ["finding.", "It", "does", "not!"])
        self.assertEqual(out[0]["start"], 0)

    def test_unmatched_words_left_alone(self):
        words = [{"text": "AI", "start": 0, "end": 1}, {"text": "triage", "start": 1, "end": 2}]
        out = restore_punctuation(words, "Completely different text.")
        self.assertEqual([w["text"] for w in out], ["AI", "triage"])

    def test_already_punctuated_unchanged(self):
        words = [{"text": "films.", "start": 0, "end": 1}]
        self.assertEqual(restore_punctuation(words, "films.")[0]["text"], "films.")


if __name__ == "__main__":
    unittest.main()
