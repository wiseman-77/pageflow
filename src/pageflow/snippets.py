"""Snippets: say a short phrase, PageFlow types the saved text instead.

Saved in the config as a list of {"triggers": [...], "text": "..."}. A
dictation expands when all of it is one trigger ("my address"), optionally
after a word like "insert" or "paste" ("insert my address"). Triggers inside a
longer sentence are left alone, so ordinary speech never changes by surprise.
"""

from __future__ import annotations

import re

_LEAD = re.compile(r"^(?:please\s+)?(?:insert|paste|type|add|put|write|use)\s+(?:the\s+|my\s+snippet\s+)?", re.I)


def _norm(text: str) -> str:
    """Lower case, no punctuation, single spaces."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def clean(items: object) -> list[dict]:
    """Keep only well formed snippets (from the config, which a user could edit by hand)."""
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        triggers = [str(t).strip() for t in item.get("triggers") or [] if str(t).strip()]
        text = str(item.get("text") or "")
        if triggers and text.strip():
            out.append({"triggers": triggers, "text": text})
    return out


def expand(spoken: str, items: object) -> str | None:
    """The saved text when the whole dictation is a snippet's trigger, else None."""
    said = _norm(spoken)
    if not said:
        return None
    rest = _norm(_LEAD.sub("", said))
    candidates = {said, rest}
    for item in clean(items):
        for trigger in item["triggers"]:
            t = _norm(trigger)
            # "my" is optional both ways: "insert my home address" finds "home address".
            if t in candidates or ("my " + t) in candidates or t.removeprefix("my ") in candidates:
                return item["text"]
    return None
