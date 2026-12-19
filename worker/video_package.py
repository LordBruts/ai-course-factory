"""A video job request -> the package `storyboard/build.py` reads, and its narration.

A YouTube video is a course package without the course: no worksheet, quiz or exam.
The storyboard's own deck (`deck.full_deck`) is the authority on clip numbering, so the
narration list is built from it: one entry per deck index, `None` for the reference
pages `deck.video_deck` never voices, so nobody pays to synthesise them.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

_SB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "video-production", "storyboard")
if os.path.isdir(_SB) and _SB not in sys.path:
    sys.path.insert(0, _SB)

from deck import full_deck, video_deck  # noqa: E402


class Section(BaseModel):
    title: str
    bullets: List[str] = Field(default_factory=list)
    notes: str
    refs: List[int] = Field(default_factory=list)


class VideoReference(BaseModel, extra="allow"):
    n: int
    citation: str
    url: Optional[str] = None


class VideoJobRequest(BaseModel):
    brand: Literal["gymramp", "radiography"]
    slug: str
    version: int = 1
    attempt: int = 1
    title: str
    subtitle: str = ""
    intro_notes: str = ""
    sections: List[Section] = Field(min_length=1, max_length=8)
    takeaways: List[str] = Field(default_factory=list)
    takeaways_notes: str = ""
    references: List[VideoReference] = Field(default_factory=list)
    references_notes: Optional[str] = None
    tts_provider: Literal["elevenlabs", "edge"] = "elevenlabs"
    transcribe: bool = True


def to_course_package(req: VideoJobRequest) -> Dict[str, Any]:
    pkg: Dict[str, Any] = {
        "course_slug": req.slug,
        "version": req.version,
        "title": req.title,
        "subtitle": req.subtitle,
        "audience": "",
        "intro_notes": req.intro_notes,
        "slides": [s.model_dump() for s in req.sections],
        "takeaways": list(req.takeaways),
        "takeaways_notes": req.takeaways_notes,
        "references": [r.model_dump() for r in req.references],
        "tts_provider": req.tts_provider,
    }
    if req.references_notes:
        pkg["references_notes"] = req.references_notes
    return pkg


def narration_texts(req: VideoJobRequest) -> List[Optional[str]]:
    pkg = to_course_package(req)
    deck = full_deck(pkg)
    _, dropped = video_deck(pkg)
    silent = {d["audio_index"] for d in dropped}
    return [None if e["audio_index"] in silent else e["notes"] for e in deck]
