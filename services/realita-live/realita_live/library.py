"""Global prompt, base motion and preset action cues for live Realita sessions."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_SHOT_PREFIX = "[Shot 1] A static shot frames <Subject 1> as in <Picture 1>."
DEFAULT_PATH = Path(__file__).with_name("library.json")
# A held cue spans whole 17-frame chunks (0.708 s each); keep cues between ~0.7 s and ~10 s.
MAX_CUE_CHUNKS = 14


@dataclass(frozen=True)
class Motion:
    id: str
    label: str
    keywords: tuple[str, ...]
    chunks: int
    text: str

    def describe(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "keywords": list(self.keywords), "chunks": self.chunks}


@dataclass(frozen=True)
class Library:
    global_prompt: str
    base: str
    motions: dict[str, Motion]

    def texts(self) -> list[str]:
        """Every motion text a session can switch to, base first."""
        return [self.base, *(motion.text for motion in self.motions.values())]

    def describe(self) -> list[dict[str, Any]]:
        return [motion.describe() for motion in self.motions.values()]


def parse(data: Any) -> Library:
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("motion library must be a version 1 object")
    lines, base, clause, motions = data.get("global"), data.get("base"), data.get("speech_clause"), data.get("motions")
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines) or not "".join(lines).strip():
        raise ValueError("global must be a non-empty list of lines")
    for name, value in (("base", base), ("speech_clause", clause)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    if not isinstance(motions, list):
        raise ValueError("motions must be a list")
    parsed: dict[str, Motion] = {}
    for item in motions:
        if not isinstance(item, dict):
            raise ValueError("each motion must be an object")
        motion_id, label, keywords = item.get("id"), item.get("label"), item.get("keywords", [])
        chunks, action = item.get("chunks"), item.get("action")
        if not isinstance(motion_id, str) or not _ID.match(motion_id) or motion_id in parsed:
            raise ValueError(f"invalid or duplicate motion id {motion_id!r}")
        if not isinstance(label, str) or not 0 < len(label) <= 16:
            raise ValueError(f"motion {motion_id}: label must have 1-16 characters")
        if not isinstance(keywords, list) or not all(isinstance(k, str) and 0 < len(k) <= 16 for k in keywords):
            raise ValueError(f"motion {motion_id}: keywords must be short strings")
        if type(chunks) is not int or not 1 <= chunks <= MAX_CUE_CHUNKS:
            raise ValueError(f"motion {motion_id}: chunks must be 1-{MAX_CUE_CHUNKS}")
        if not isinstance(action, str) or not action.strip():
            raise ValueError(f"motion {motion_id}: action must be a non-empty string")
        text = f"{_SHOT_PREFIX} {action.strip()} {clause.strip()}"
        parsed[motion_id] = Motion(motion_id, label, tuple(keywords), chunks, text)
    return Library("\n".join(lines).strip(), base.strip(), parsed)


def load(path: Path = DEFAULT_PATH) -> Library:
    return parse(json.loads(path.read_text(encoding="utf-8")))
