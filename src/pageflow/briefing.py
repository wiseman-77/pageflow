"""Daily briefing ("what's my day?") and questions about the screen.

The briefing collects today's calendar and unread email (when Google Calendar
and Gmail are connected through Composio) and PageFlow's own reminders, then
asks the model for a short spoken-style summary.

Looking at the screen captures only the window that was in front when the user
asked, and only when they ask about it. The picture goes to the user's own
AI provider with the question and is not saved.
"""

from __future__ import annotations

import ctypes
import json
import sys
from datetime import datetime, timedelta

from . import composio, reminders
from .config import AppConfig

BRIEFING_PROMPT = """You give the user a short briefing of the rest of their day, to be read aloud. Greet them to suit the time (morning, afternoon or evening).
Use only the data given. Start with one friendly line, then short sections in this order, skipping any
with nothing in them: **Meetings** (time and title, and who when useful), **Email** (who wrote and what it
is about, most important first, at most 5), **Reminders**. End with one line on what to do first.
Times in 12-hour format. Plain words, short lines, no tables, no IDs. If a source is missing, say so in
one short line at the end (for example: Connect Google Calendar on the Apps page to see meetings)."""

from .screen import SCREEN_PROMPT  # noqa: E402 (kept here for older imports)

_EMAIL_KEYS = ("sender", "from", "subject", "snippet", "preview", "messagetimestamp", "date", "labelids")


def _connected(config: AppConfig) -> set[str]:
    return {composio.norm(a) for a in config.composio_apps.split(",") if a.strip()}


def _events_today(config: AppConfig) -> list[dict] | None:
    now = datetime.now().astimezone()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    data = composio.execute(
        config.composio_api_key.strip(),
        config.composio_user_id.strip(),
        composio.CALENDAR_LIST,
        {
            "timeMin": now.isoformat(timespec="seconds"),
            "timeMax": (start + timedelta(days=1)).isoformat(timespec="seconds"),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 20,
        },
    )
    items = data.get("items")
    if items is None and isinstance(data.get("data"), dict):
        items = data["data"].get("items")
    out = []
    for ev in items or []:
        if not isinstance(ev, dict) or ev.get("status") == "cancelled":
            continue
        when = (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""
        people = [
            str(a.get("displayName") or a.get("email") or "")
            for a in ev.get("attendees") or []
            if isinstance(a, dict) and not a.get("self") and not a.get("resource")
        ]
        out.append({"title": ev.get("summary") or "(no title)", "start": when, "people": people[:6],
                    "online": bool(ev.get("hangoutLink") or ev.get("conferenceData"))})
    return out


def _unread_email(config: AppConfig) -> list[dict] | None:
    tool = composio.Tool("GMAIL_FETCH_EMAILS", "List Gmail messages", tags=["readOnlyHint"])
    data = composio.execute(
        config.composio_api_key.strip(),
        config.composio_user_id.strip(),
        tool,
        {"query": "is:unread in:inbox newer_than:2d", "max_results": 8, "verbose": False, "include_payload": False},
    )
    messages = data.get("messages")
    if messages is None and isinstance(data.get("data"), dict):
        messages = data["data"].get("messages")
    out = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        slim = {k: v for k, v in msg.items() if k.lower() in _EMAIL_KEYS and isinstance(v, (str, list))}
        out.append({k: (v[:240] if isinstance(v, str) else v) for k, v in slim.items()})
    return out


def collect(config: AppConfig) -> dict:
    """Everything the briefing is made from. Sources that fail are noted, not fatal."""
    now = datetime.now()
    end_of_day = now.replace(hour=23, minute=59)
    data: dict = {"now": now.strftime("%A %d %B %Y, %I:%M %p")}
    data["reminders"] = [
        {"when": r.due_at.strftime("%I:%M %p"), "text": r.text, "kind": r.kind}
        for r in reminders.pending()
        if r.due_at <= end_of_day
    ]
    apps = _connected(config) if config.composio_api_key.strip() else set()
    missing = []
    if "googlecalendar" in apps:
        try:
            data["meetings"] = _events_today(config)
        except composio.ComposioError as exc:
            missing.append(f"Calendar could not be read: {exc}")
    else:
        missing.append("Google Calendar is not connected")
    if "gmail" in apps:
        try:
            data["unread_email"] = _unread_email(config)
        except composio.ComposioError as exc:
            missing.append(f"Email could not be read: {exc}")
    else:
        missing.append("Gmail is not connected")
    data["missing"] = missing
    return data


def briefing_input(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)[:20000]


# ----- the window in front ------------------------------------------------------


def capture_window(hwnd: int, max_width: int = 1600) -> bytes | None:
    """A JPEG of what is on screen inside the window `hwnd` (as the user sees it), or None."""
    if sys.platform != "win32" or not hwnd:
        return None
    from . import screen

    shot = screen.capture(hwnd, with_controls=False)
    return shot.jpeg if shot else None
