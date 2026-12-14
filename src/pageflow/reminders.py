"""Reminders and timers set by voice ("remind me in 20 minutes to call mom").

They are kept in reminders.json so they survive a restart. The app checks
every second for ones that are due and shows them; ones that came due while
PageFlow was closed are shown as missed when it starts again.
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime

from .config import get_app_data_dir

_lock = threading.Lock()
_items: list["Reminder"] | None = None


@dataclass
class Reminder:
    id: str
    due: str  # ISO local time
    text: str
    kind: str = "reminder"  # "reminder" or "timer"

    @property
    def due_at(self) -> datetime:
        return datetime.fromisoformat(self.due)


def _path():
    return get_app_data_dir() / "reminders.json"


def _load() -> list[Reminder]:
    global _items
    if _items is None:
        try:
            raw = json.loads(_path().read_text(encoding="utf-8"))
            _items = [Reminder(**r) for r in raw if isinstance(r, dict)]
        except Exception:
            _items = []
    return _items


def _save() -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(r) for r in _load()], indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def add(due: datetime, text: str, kind: str = "reminder") -> Reminder:
    item = Reminder(uuid.uuid4().hex[:10], due.replace(microsecond=0).isoformat(), text.strip(), kind)
    with _lock:
        _load().append(item)
        _save()
    return item


def pending() -> list[Reminder]:
    with _lock:
        return sorted(_load(), key=lambda r: r.due)


def pop_due(now: datetime | None = None) -> list[Reminder]:
    """Remove and return every reminder that is due."""
    now = now or datetime.now()
    with _lock:
        items = _load()
        due = [r for r in items if r.due_at <= now]
        if due:
            items[:] = [r for r in items if r.due_at > now]
            _save()
    return due


def clear() -> int:
    with _lock:
        items = _load()
        n = len(items)
        items.clear()
        _save()
    return n


def reset_cache() -> None:
    """Forget the in-memory list (tests point the data folder somewhere else)."""
    global _items
    with _lock:
        _items = None
