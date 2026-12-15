"""Things PageFlow remembers about the user, to use in commands and answers.

Facts are short sentences ("Rahul is my manager", "I write emails in British
English"). They come from the user ("remember that ...") or from the model,
which may add one when a command reveals something lasting about the user.
They are stored in memory.json next to the settings, shown on the Ask &
Control page, and sent to the user's AI provider with their commands.
"""

from __future__ import annotations

import difflib
import json
import re
import threading
import time

from .config import get_app_data_dir

MAX_FACTS = 80
MAX_FACT_CHARS = 200
_lock = threading.Lock()

# Never kept, even when the model or the user offers it.
_SENSITIVE = re.compile(
    r"\b(password|passcode|pin|otp|cvv|card number|credit card|debit card|bank account|account number|"
    r"ifsc|aadhaa?r|pan number|ssn|social security|api key|secret|token|login)\b|\d{9,}",
    re.IGNORECASE,
)


def _path():
    return get_app_data_dir() / "memory.json"


def load() -> list[dict]:
    """[{"text", "added", "source"}], oldest first."""
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in data if isinstance(f, dict) and str(f.get("text") or "").strip()] if isinstance(data, list) else []


def save(facts: list[dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(facts[-MAX_FACTS:], indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def clean_fact(text: str) -> str:
    """A tidy one-line fact, or "" when it must not be kept."""
    fact = " ".join(str(text).split()).strip(" -*").rstrip(".")
    # Kept in the user's own words: "Rahul is my manager", not "Rahul is the user's manager".
    fact = re.sub(r"\bthe user's\b", "my", fact, flags=re.IGNORECASE)
    fact = re.sub(r"^the user is\b", "I am", fact, flags=re.IGNORECASE)
    fact = re.sub(r"^the user\b", "I", fact, flags=re.IGNORECASE)
    if not fact or len(fact) > MAX_FACT_CHARS or _SENSITIVE.search(fact):
        return ""
    return fact[:1].upper() + fact[1:]


def add(text: str, source: str = "you") -> str:
    """Remember a fact. A close duplicate is replaced by the newer wording.
    Returns the fact as stored, or "" when it was not kept."""
    fact = clean_fact(text)
    if not fact:
        return ""
    with _lock:
        facts = load()
        key = _norm(fact)
        facts = [
            f for f in facts
            if difflib.SequenceMatcher(None, _norm(f["text"]), key).ratio() < 0.85
        ]
        facts.append({"text": fact, "added": time.time(), "source": source})
        save(facts)
    return fact


def forget(query: str) -> list[str]:
    """Forget the facts that match `query` (all its words, or a close match). Returns what was removed."""
    words = [w for w in _norm(query).split() if len(w) > 2 and w not in {"that", "the", "about", "what", "you"}]
    if not words:
        return []
    with _lock:
        facts = load()
        keep, removed = [], []
        for f in facts:
            text = _norm(f["text"])
            hit = all(w in text for w in words) or difflib.SequenceMatcher(None, text, _norm(query)).ratio() >= 0.7
            (removed if hit else keep).append(f)
        if removed:
            save(keep)
    return [f["text"] for f in removed]


def remove_exact(text: str) -> None:
    with _lock:
        save([f for f in load() if f["text"] != text])


def clear() -> None:
    with _lock:
        save([])


def prompt_block(facts: list[dict] | None = None) -> str:
    """The facts for a system prompt, or "" when there are none."""
    facts = load() if facts is None else facts
    if not facts:
        return ""
    lines = "\n".join(f"- {f['text']}" for f in facts[-MAX_FACTS:])
    return "What you know about the user (use it when it helps; never mention this list unless asked):\n" + lines


_NOT_NAMES = {
    "i", "i'm", "i've", "my", "me", "mine", "the", "a", "an", "he", "she", "they", "we", "you", "it", "this",
    "that", "our", "his", "her", "their", "its", "mr", "mrs", "ms", "dr", "english", "hindi", "monday",
    "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "march",
    "april", "may", "june", "july", "august", "september", "october", "november", "december",
}
# A first word is a name only when the fact is about it ("Priya is my sister", "Rahul's team ...").
_ABOUT_FIRST = re.compile(r"^[A-Z][\w-]*(?:'s|\s+(?:is|was|works|lives|runs|leads|manages|has))\b")


def names(facts: list[dict] | None = None) -> list[str]:
    """Names of people, places and companies in the facts ("Priya", "Acme"), for dictation spelling."""
    facts = load() if facts is None else facts
    found: dict[str, str] = {}
    for f in facts:
        text = str(f.get("text") or "")
        for i, m in enumerate(re.finditer(r"\b[A-Z][a-zA-Z]+(?:-[A-Z][a-zA-Z]+)?\b", text)):
            word = m.group(0)
            if word.lower() in _NOT_NAMES or len(word) < 3:
                continue
            if m.start() == 0 and not _ABOUT_FIRST.match(text):
                continue  # "Always sign as Sam": a capital that only starts the sentence
            found.setdefault(word.lower(), word)
    return list(found.values())


def with_names(vocabulary: str) -> str:
    """The custom vocabulary (comma-separated) plus remembered names it does not have yet."""
    have = {t.strip().lower() for t in vocabulary.split(",") if t.strip()}
    extra = [n for n in names() if n.lower() not in have]
    if not extra:
        return vocabulary
    return ", ".join([t for t in [vocabulary.strip().rstrip(",")] if t] + extra)


LEARN_RULE = (
    "Memory: when the user's words reveal a lasting fact about them that would help with later requests "
    "(their name, job, the people they work with and who those people are, places they go, how they like "
    "things written), add one final line 'REMEMBER: <the fact in the user's own words, first person, e.g. Priya "
    "is my sister>'. This applies to TEXT, ANSWER and ACTION replies alike. "
    "Only new facts, at most one line, never for one-off details, and never for passwords, numbers of "
    "cards or accounts, health, money or anything private."
)
