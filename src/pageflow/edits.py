"""Voice edits of what PageFlow just typed: "scratch that".

Said on its own ("scratch that", "delete that", "undo that"), it removes the
last dictation PageFlow typed. Said in the middle of a dictation ("meet at
five, scratch that, meet at six"), only the words after it are kept, like
"no no no". Only "scratch that" counts in the middle: "remove that" or
"delete that" are ordinary words inside a sentence.
"""

from __future__ import annotations

import re

_INLINE = re.compile(r"\bscratch\s+that\b[\s.,!;:-]*", re.IGNORECASE)
_WHOLE = {
    "scratch that",
    "scratch it",
    "delete that",
    "delete it",
    "undo that",
    "undo",
    "remove that",
    "erase that",
    "delete the last one",
    "delete what i said",
    "isko hatao",
    "ise hatao",
    "hatao",
}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def is_scratch(text: str) -> bool:
    """True when the whole dictation asks to remove the last one."""
    return _norm(text) in _WHOLE


def apply_scratch(text: str) -> tuple[str, bool]:
    """Keep only the words after the last "scratch that". Returns (text, found)."""
    last = None
    for last in _INLINE.finditer(text):
        pass
    if last is None:
        return text, False
    rest = text[last.end():].strip()
    return (rest[:1].upper() + rest[1:]), True


def typed_length(text: str) -> int:
    """How many Backspace presses remove `text` (a line break counts once)."""
    return len(text.replace("\r\n", "\n"))
