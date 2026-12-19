"""Brand selection tests.

The video worker renders for two channels. GymRamp must keep its exact look when no
brand is chosen; the radiography brand is selected per job through VP_BRAND_DIR.

    python tests/video-production/test_brand.py
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VP = os.path.join(ROOT, "video-production")
sys.path.insert(0, os.path.join(VP, "templates", "motion"))
sys.path.insert(0, os.path.join(VP, "editing"))

from components import Tokens  # noqa: E402
import timeline  # noqa: E402

GYMRAMP_DIR = os.path.join(VP, "brand")
RADIOGRAPHY_DIR = os.path.join(VP, "brand", "radiography")


def _luminance(hex_rgb: str) -> float:
    """WCAG 2.1 relative luminance."""
    h = hex_rgb.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255.0
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def _contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _keys(tree, prefix=""):
    if isinstance(tree, dict):
        out = set()
        for k, v in tree.items():
            out |= _keys(v, prefix + "/" + k)
        return out
    return {prefix}


class BrandSelection(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.pop("VP_BRAND_DIR", None)

    def tearDown(self):
        os.environ.pop("VP_BRAND_DIR", None)
        if self._saved is not None:
            os.environ["VP_BRAND_DIR"] = self._saved

    def test_default_is_gymramp(self):
        self.assertEqual(Tokens().accent, "#FF6B2C")
        self.assertEqual(timeline._brand()["colors"]["accent"]["primary"], "#FF6B2C")

    def test_env_selects_radiography(self):
        os.environ["VP_BRAND_DIR"] = RADIOGRAPHY_DIR
        self.assertEqual(Tokens().accent, "#0FA3A3")
        self.assertEqual(timeline._brand()["colors"]["accent"]["primary"], "#0FA3A3")

    def test_brand_name_follows_brand(self):
        self.assertEqual(Tokens().brand_name, "GYMRAMP")
        os.environ["VP_BRAND_DIR"] = RADIOGRAPHY_DIR
        self.assertEqual(Tokens().brand_name, "AI × RADIOGRAPHY")

    def test_no_hardcoded_brand_name_in_templates(self):
        motion = os.path.join(VP, "templates", "motion")
        for name in os.listdir(motion):
            if name.endswith(".py"):
                with open(os.path.join(motion, name), encoding="utf-8") as fh:
                    self.assertNotIn('"GYMRAMP"', fh.read(), name)
                    fh.seek(0)
                    self.assertNotIn(">GYMRAMP<", fh.read(), name)

    def test_explicit_dir_beats_env(self):
        os.environ["VP_BRAND_DIR"] = RADIOGRAPHY_DIR
        self.assertEqual(Tokens(GYMRAMP_DIR).accent, "#FF6B2C")


class RadiographyTokens(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(RADIOGRAPHY_DIR, "colors.json"), encoding="utf-8") as fh:
            self.colors = json.load(fh)

    def test_radiography_contrast(self):
        c = self.colors
        self.assertGreaterEqual(_contrast(c["ink"]["inverse"], c["accent"]["primaryDeep"]), 4.5)
        self.assertGreaterEqual(_contrast(c["accent"]["primaryDeep"], c["surface"]["page"]), 3.0)

    def test_radiography_files_complete(self):
        for name in ("colors", "typography", "spacing", "motion", "identity"):
            with open(os.path.join(GYMRAMP_DIR, name + ".json"), encoding="utf-8") as fh:
                gym = json.load(fh)
            with open(os.path.join(RADIOGRAPHY_DIR, name + ".json"), encoding="utf-8") as fh:
                rad = json.load(fh)
            self.assertEqual(_keys(rad), _keys(gym), name)


if __name__ == "__main__":
    unittest.main()
