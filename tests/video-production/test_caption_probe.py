"""QA's captions_visible probe: is a caption drawn in the bottom band at time t?

Found on a live render (job ai-context-repeat-ctpa-v902-a1): the caption "BY THE" was
plainly on screen at 0.3 s, but QA failed the video. The band is compared at 192x28 grey
pixels, and short words on the dark title screen change only 34-43 of them, under the old
1% bar (54). With no caption the count was 0 at every sampled gap, so an absolute floor
well above zero still refuses a video whose captions are missing.

    python -m unittest discover -s tests/video-production
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "video-production", "qa"))

from checks import _caption_drawn  # noqa: E402

BAND = 192 * 28


def frames(changed: int):
    base = bytes([20] * BAND)
    final = bytes([235] * changed + [20] * (BAND - changed))
    return base, final


class CaptionProbe(unittest.TestCase):
    def test_short_caption_on_dark_title_counts_as_drawn(self):
        self.assertTrue(_caption_drawn(*frames(34)))

    def test_no_caption_is_not_drawn(self):
        self.assertFalse(_caption_drawn(*frames(0)))

    def test_encoding_speckle_is_not_a_caption(self):
        self.assertFalse(_caption_drawn(*frames(5)))

    def test_unreadable_frame_is_not_drawn(self):
        self.assertFalse(_caption_drawn(b"", b""))
        self.assertFalse(_caption_drawn(bytes(10), bytes(12)))


if __name__ == "__main__":
    unittest.main()
