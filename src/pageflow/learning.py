"""Learn custom words from the user's corrections.

When the user fixes a dictation in History, replaced words that look like
names or terms (PageFlow, iPhone, GPT4) are added to Custom words, so
the next dictation spells them the user's way.
"""

from __future__ import annotations

import difflib
import re

_WORD = re.compile(r"[^\W_][\w'.\-]*", re.UNICODE)
_SENTENCE_END = (".", "!", "?", "\n")

# Longest phrase (in words) learned from one replacement.
MAX_TERM_WORDS = 3


def _tokens(text: str) -> list[tuple[str, int]]:
    """Words with their start offsets; trailing dots and hyphens are trimmed."""
    out = []
    for m in _WORD.finditer(text):
        word = m.group(0).rstrip(".-'")
        if word:
            out.append((word, m.start()))
    return out


def _at_sentence_start(text: str, offset: int) -> bool:
    before = text[:offset].rstrip(" \t\"'(")
    return not before or before.endswith(_SENTENCE_END)


def _looks_like_term(word: str, sentence_start: bool) -> bool:
    """A name or term worth remembering, not an everyday word."""
    if any(ch.isdigit() for ch in word) and any(ch.isalpha() for ch in word):
        return True
    if any(ch.isupper() for ch in word[1:]):
        return True  # PageFlow, iPhone, GPT
    if word[:1].isupper() and not sentence_start:
        return True  # a capitalized name in the middle of a sentence
    return False


def learned_terms(old_text: str, new_text: str) -> list[str]:
    """Terms the user introduced by correcting old_text into new_text."""
    old = _tokens(old_text)
    new = _tokens(new_text)
    matcher = difflib.SequenceMatcher(a=[w.lower() for w, _ in old], b=[w.lower() for w, _ in new], autojunk=False)
    terms: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            # A case-only fix (pageflow -> PageFlow) still teaches the spelling.
            for (ow, _), (nw, off) in zip(old[i1:i2], new[j1:j2]):
                if ow != nw and _looks_like_term(nw, _at_sentence_start(new_text, off)):
                    terms.append(nw)
            continue
        if tag != "replace" or (i2 - i1) > MAX_TERM_WORDS or (j2 - j1) > MAX_TERM_WORDS:
            continue
        words = new[j1:j2]
        if any(_looks_like_term(w, _at_sentence_start(new_text, off)) for w, off in words):
            terms.append(" ".join(w for w, _ in words))
    return list(dict.fromkeys(terms))


def merge_vocabulary(vocabulary: str, terms: list[str]) -> tuple[str, list[str]]:
    """Add terms to a comma-separated vocabulary. Returns (new value, terms added)."""
    existing = [t.strip() for t in vocabulary.split(",") if t.strip()]
    known = {t.lower() for t in existing}
    added = []
    for term in terms:
        if term.lower() not in known:
            existing.append(term)
            known.add(term.lower())
            added.append(term)
    return ", ".join(existing), added
