"""The presenter name card: drawn when the course names one, absent when it does not.

The card is an overlay, not a board element, so a course without a presenter must render
exactly the HTML it rendered before the card existed — that is what keeps the committed
faceless sample valid.

    python -m unittest discover -s tests/video-production
"""

import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VP = os.path.join(ROOT, "video-production")
sys.path.insert(0, os.path.join(VP, "templates", "motion"))
sys.path.insert(0, os.path.join(VP, "templates", "faceless"))

from composition import build_composition  # noqa: E402

STORYBOARD = os.path.join(ROOT, "samples", "faceless", "storyboard.json")
WHO = {"name": "Jordan Ellis", "title": "Head of Coaching", "company": "GymRamp"}


def build(storyboard):
    tmp = tempfile.mkdtemp()
    manifest = build_composition(storyboard, os.path.join(tmp, "project"), narration=[],
                                 total_seconds=storyboard["total_seconds"])
    with open(manifest["index"], encoding="utf-8") as fh:
        return manifest, fh.read()


@unittest.skipUnless(os.path.exists(STORYBOARD), "no faceless storyboard")
class TestPresenterCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STORYBOARD, encoding="utf-8") as fh:
            cls.sb = json.load(fh)

    def test_no_presenter_renders_exactly_as_before(self):
        plain = dict(self.sb)
        plain.pop("presenter", None)
        _, html = build(plain)
        self.assertNotIn("sc-presenter", html)
        # and an empty or nameless block is the same as no block at all
        for empty in ({}, {"name": ""}, {"title": "Head of Coaching"}):
            _, other = build({**plain, "presenter": empty})
            self.assertEqual(html, other, "presenter=%r changed the HTML" % (empty,))

    def test_named_presenter_gets_a_strip_over_the_opening(self):
        manifest, html = build({**self.sb, "presenter": WHO})
        self.assertIn('id="sc-presenter"', html)
        self.assertIn("Jordan Ellis", html)
        self.assertIn("Head of Coaching · GymRamp", html)
        card = next(c for c in manifest["clips"] if c["clip_id"] == "sc-presenter")
        opening_end = self.sb["boards"][0]["end"]
        self.assertGreater(card["start"], 0.0)
        self.assertLess(card["start"] + card["duration"], opening_end,
                        "the strip outlives the opening board")
        # It must stay clear of the caption band, which starts at 804 px.
        top = int(re.search(r"#sc-presenter .lt-card \{[^}]*top:(\d+)px", html, re.S).group(1))
        self.assertLessEqual(top + 140, 804)

    def test_title_alone_is_allowed(self):
        _, html = build({**self.sb, "presenter": {"name": "Jordan Ellis", "title": "Head of Coaching"}})
        self.assertIn("Head of Coaching", html)
        self.assertNotIn("Head of Coaching ·", html)


if __name__ == "__main__":
    unittest.main()
