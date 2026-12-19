"""YouTube video request -> the storyboard's package, and narration in clip order.

The storyboard numbers narration clips with `deck.full_deck`; a text placed at the wrong
index plays over the wrong page. These tests pin the order to the storyboard's own deck.

    python -m unittest discover -s worker/tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("JOBS_ROOT", tempfile.mkdtemp())
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "video-production" / "storyboard"))

from pydantic import ValidationError  # noqa: E402

import video_package as vp  # noqa: E402
from deck import full_deck, video_deck  # noqa: E402

REFS = [{"n": i, "citation": "Author %d (2025). Title." % i, "url": "https://example.org/%d" % i,
         "year": 2025, "design": "observational"} for i in range(1, 12)]


def request(**over):
    body = {
        "brand": "radiography", "slug": "ai-triage-for-chest-x-ray", "version": 1, "attempt": 1,
        "title": "AI triage for chest X-ray", "subtitle": "What the evidence says",
        "intro_notes": "AI triage tools now sort chest X-rays by urgency.",
        "sections": [{"title": "Section %d" % i, "bullets": ["Point %d" % i],
                      "notes": "Narration for section %d [%d]." % (i, i), "refs": [i]} for i in range(1, 7)],
        "takeaways": ["One", "Two"], "takeaways_notes": "Two things to remember.",
        "references": REFS, "references_notes": "Every source is listed below and in the description.",
        "tts_provider": "edge", "transcribe": False,
    }
    body.update(over)
    return vp.VideoJobRequest(**body)


class Package(unittest.TestCase):
    def test_order_matches_storyboard_deck(self):
        req = request()
        pkg = vp.to_course_package(req)
        texts = vp.narration_texts(req)
        deck = full_deck(pkg)
        self.assertEqual(len(texts), len(deck))
        kept, dropped = video_deck(pkg)
        for e in kept:
            self.assertEqual(texts[e["audio_index"]], e["notes"])
        for d in dropped:
            self.assertIsNone(texts[d["audio_index"]])
        self.assertEqual(len(dropped), 2)  # 11 references = 3 pages; pages 2-3 are never voiced

    def test_references_notes_used(self):
        pkg = vp.to_course_package(request())
        closing = [e for e in full_deck(pkg) if e["kind"] == "references"][0]
        self.assertEqual(closing["notes"], "Every source is listed below and in the description.")

    def test_gymramp_default_unchanged(self):
        pkg = json.loads((HERE / "fixture_package.json").read_text())
        closing = [e for e in full_deck(pkg) if e["kind"] == "references"][0]
        self.assertTrue(closing["notes"].startswith("Every claim in this course is linked"))

    def test_reference_extras_survive(self):
        pkg = vp.to_course_package(request())
        self.assertEqual(pkg["references"][0]["design"], "observational")
        self.assertEqual(pkg["course_slug"], "ai-triage-for-chest-x-ray")
        self.assertEqual(pkg["slides"][0]["refs"], [1])

    def test_rejects_empty_sections(self):
        with self.assertRaises(ValidationError):
            request(sections=[])

    def test_rejects_unknown_brand(self):
        with self.assertRaises(ValidationError):
            request(brand="other")


if __name__ == "__main__":
    unittest.main()
