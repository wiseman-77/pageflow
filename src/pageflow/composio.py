"""Composio: run tasks in the user's online apps (Gmail, Slack, Notion, Calendar ...).

PageFlow talks to Composio's REST API (v3.1) over plain HTTP. The user pastes a
Composio API key and connects apps; sign-in happens on Composio's own pages, so
PageFlow never sees app passwords.

A spoken "app task" goes through three steps:
1. find_tools: Composio's tool search picks candidate tools for the task.
2. The language model chooses one tool and fills in its arguments (plan_task).
3. Tools that only read run at once; anything that sends, creates, changes or
   deletes waits for the user to press Approve in PageFlow (execute).
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

import httpx

BASE_URL = "https://backend.composio.dev/api/v3.1"
KEY_URL = "https://platform.composio.dev"

# Slug words that mean a tool only reads (GMAIL_FETCH_EMAILS, SLACK_LIST_CHANNELS ...).
_READ_VERBS = {"GET", "LIST", "FETCH", "SEARCH", "FIND", "READ", "RETRIEVE", "QUERY", "LOOKUP", "VIEW"}
# Payments and money moves are never run from a voice command.
_BLOCKED = re.compile(r"PAY|PAYMENT|TRANSFER|REFUND|CHARGE|PAYOUT|INVOICE_SEND|WITHDRAW|PURCHASE|ORDER_CREATE|TRADE")


class ComposioError(Exception):
    pass


@dataclass
class Tool:
    slug: str
    description: str = ""
    schema: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)

    @property
    def app(self) -> str:
        return self.slug.split("_", 1)[0].lower()

    @property
    def read_only(self) -> bool:
        if "readOnlyHint" in self.tags:
            return True
        words = self.slug.upper().split("_")[1:]
        return bool(words) and words[0] in _READ_VERBS

    @property
    def blocked(self) -> bool:
        return bool(_BLOCKED.search(self.slug.upper()))


@dataclass
class PlannedCall:
    tool: Tool
    arguments: dict
    summary: str  # one line in plain words: what will happen


_NAMES = {
    "gmail": "Gmail", "googlecalendar": "Google Calendar", "googledrive": "Google Drive", "googledocs": "Google Docs",
    "googlesheets": "Google Sheets", "googlemeet": "Google Meet", "github": "GitHub", "linkedin": "LinkedIn",
    "youtube": "YouTube", "whatsapp": "WhatsApp", "hubspot": "HubSpot", "clickup": "ClickUp",
    "googletasks": "Google Tasks",
}


def norm(app: str) -> str:
    """Composio's toolkit slug form: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", app.lower())


def display_name(app: str) -> str:
    slug = norm(app)
    return _NAMES.get(slug, slug.capitalize())


# Words in a question that point at one of the user's own apps.
_APP_WORDS = [
    (r"\b(e-?mails?|inbox|gmail|mails?)\b", "gmail"),
    (r"\b(calendar|meetings?|events?|schedule|am i free)\b", "googlecalendar"),
    (r"\bslack\b", "slack"),
    (r"\bnotion\b", "notion"),
    (r"\b(google )?drive\b", "googledrive"),
    (r"\bgithub\b", "github"),
    (r"\boutlook\b", "outlook"),
]
_CANT = re.compile(
    r"\b(can ?not|can't|cannot|unable|don't have|do not have|no access|not able|not connected|isn't connected)\b", re.I
)


def rescue_answer(question: str, answer: str) -> dict | None:
    """When the model answers "I can't check your emails" instead of using an app,
    turn it into an app task. Returns the action, or None to keep the answer."""
    if not _CANT.search(answer):
        return None
    q = question.lower()
    for pattern, app in _APP_WORDS:
        if re.search(pattern, q):
            return {"action": "app_task", "app": app, "task": question.strip()}
    return None


# Apps shown on the Apps page: slug, colour, what to say.
POPULAR = [
    ("gmail", "#EA4335", "Read, send and reply to email"),
    ("googlecalendar", "#4285F4", "Check your day, add events"),
    ("slack", "#611F69", "Post and read messages"),
    ("notion", "#787774", "Make pages and notes"),
    ("googledrive", "#0F9D58", "Find and share files"),
    ("github", "#6E7681", "Issues and pull requests"),
    ("outlook", "#0078D4", "Email and calendar"),
    ("googlesheets", "#34A853", "Add rows, read sheets"),
    ("googledocs", "#4285F4", "Write and edit docs"),
    ("linear", "#5E6AD2", "Create and update issues"),
    ("trello", "#0079BF", "Cards and boards"),
    ("todoist", "#E44332", "Tasks and to-dos"),
]
COLORS = {slug: color for slug, color, _ in POPULAR}


# ----- app logos ------------------------------------------------------------------

LOGO_URL = "https://logos.composio.dev/api/{slug}"


def _logo_cache_dir():
    from .config import get_app_data_dir

    return get_app_data_dir() / "app_logos"


def logo_bytes(app: str) -> bytes | None:
    """The app's logo: bundled for the popular apps, else downloaded earlier."""
    from .ui_icons import APP_LOGO_DIR

    slug = norm(app)
    for folder in (APP_LOGO_DIR, _logo_cache_dir()):
        for ext in ("svg", "png"):
            path = folder / f"{slug}.{ext}"
            if path.exists():
                try:
                    return path.read_bytes()
                except OSError:
                    pass
    return None


def fetch_logos(apps: list[str]) -> bool:
    """Download logos that are not on this PC yet (from Composio's logo service).
    Returns True when at least one was added."""
    added = False
    for app in apps:
        slug = norm(app)
        if not slug or logo_bytes(slug) is not None:
            continue
        try:
            resp = httpx.get(LOGO_URL.format(slug=slug), timeout=10.0, follow_redirects=True)
        except httpx.HTTPError:
            continue
        kind = resp.headers.get("content-type", "")
        body = resp.content
        if resp.status_code != 200 or len(body) > 300_000:
            continue
        if "svg" in kind:
            if re.search(rb"<script|foreignObject|href=\"(?!#)", body, re.I):
                continue  # only plain drawings
            ext = "svg"
        elif "png" in kind:
            ext = "png"
        else:
            continue
        try:
            folder = _logo_cache_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{slug}.{ext}").write_bytes(body)
            added = True
        except OSError:
            pass
    return added


# ----- recent actions (shown on the Apps page) -----------------------------------


def _log_path():
    from .config import get_app_data_dir

    return get_app_data_dir() / "apps_log.json"


def log_action(summary: str, ok: bool, app: str = "") -> None:
    """Remember an app action PageFlow ran (newest first, last 50)."""
    from datetime import datetime

    try:
        path = _log_path()
        items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        items.insert(0, {"time": datetime.now().isoformat(timespec="seconds"), "summary": summary[:200], "ok": ok, "app": app})
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[:50], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except (OSError, ValueError):
        pass  # the log is only a convenience


def recent_actions() -> list[dict]:
    try:
        path = _log_path()
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        return [d for d in data if isinstance(d, dict)]
    except (OSError, ValueError):
        return []


def new_user_id() -> str:
    return f"pageflow-{uuid.uuid4().hex[:16]}"


def _request(method: str, path: str, key: str, timeout: float = 30.0, **kwargs) -> dict:
    if not key.strip():
        raise ComposioError("Add your Composio API key on the Ask & Control page.")
    try:
        resp = httpx.request(
            method, BASE_URL + path, headers={"x-api-key": key.strip()}, timeout=timeout, **kwargs
        )
    except httpx.TimeoutException as exc:
        raise ComposioError("Composio took too long to answer. Try again.") from exc
    except httpx.HTTPError as exc:
        raise ComposioError(f"Could not reach Composio: {exc}") from exc
    if resp.status_code in (401, 403):
        raise ComposioError("Composio did not accept the API key. Check it on the Ask & Control page.")
    if resp.status_code >= 400:
        try:
            data = resp.json()
            err = data.get("error") if isinstance(data, dict) else None
            detail = (err.get("message") if isinstance(err, dict) else err) or data.get("message") or data
        except Exception:
            detail = resp.text[:200]
        raise ComposioError(f"Composio error ({resp.status_code}): {str(detail)[:240]}")
    try:
        return resp.json()
    except ValueError:
        return {}


# ----- connections -------------------------------------------------------------


def connected_apps(key: str, user_id: str) -> list[str]:
    """Slugs of the apps this user has connected and that are ready to use."""
    data = _request(
        "GET", "/connected_accounts", key, params={"user_ids": [user_id], "statuses": ["ACTIVE"], "limit": 200}
    )
    apps = []
    for item in data.get("items", []) or []:
        slug = ((item.get("toolkit") or {}).get("slug") or "").lower()
        if slug and item.get("status", "ACTIVE") == "ACTIVE" and not item.get("is_disabled"):
            apps.append(slug)
    return sorted(set(apps))


def _session(key: str, user_id: str) -> str:
    data = _request("POST", "/tool_router/session", key, json={"user_id": user_id})
    sid = data.get("session_id") or data.get("id")
    if not sid:
        raise ComposioError("Composio did not start a session.")
    return str(sid)


def connect_link(key: str, user_id: str, app: str) -> str:
    """A Composio page where the user signs in to the app; opened in their browser."""
    app = re.sub(r"[^a-z0-9_]", "", app.lower().replace(" ", ""))
    if not app:
        raise ComposioError("Type the app's name, like gmail or slack.")
    sid = _session(key, user_id)
    data = _request("POST", f"/tool_router/session/{sid}/link", key, json={"toolkit": app})
    url = data.get("redirect_url") or data.get("redirectUrl")
    if not url:
        raise ComposioError(f"Composio gave no sign-in page for '{app}'. Check the app name.")
    return str(url)


# ----- tools ---------------------------------------------------------------------


def find_tools(key: str, user_id: str, task: str, limit: int = 6) -> list[Tool]:
    """Candidate tools for a task, with their input schemas."""
    sid = _session(key, user_id)
    data = _request(
        "POST", f"/tool_router/session/{sid}/search", key, json={"queries": [{"use_case": task[:1000]}]}
    )
    slugs: list[str] = []
    schemas: dict = {}
    for result in data.get("results", []) or []:
        slugs += list(result.get("primary_tool_slugs") or []) + list(result.get("related_tool_slugs") or [])
        if isinstance(result.get("tool_schemas"), dict):
            schemas.update(result["tool_schemas"])
    if isinstance(data.get("tool_schemas"), dict):
        schemas.update(data["tool_schemas"])
    tools: list[Tool] = []
    for slug in list(dict.fromkeys(slugs))[:limit]:
        info = schemas.get(slug) or {}
        schema = info.get("input_schema") or info.get("input_parameters")
        desc = info.get("description", "")
        tags = info.get("tags") or []
        if not schema:
            full = _request("GET", f"/tools/{slug}", key, params={"toolkit_versions": "latest"})
            schema = full.get("input_parameters") or {}
            desc = desc or full.get("description", "")
            tags = tags or full.get("tags") or []
        tools.append(Tool(slug, str(desc)[:400], schema or {}, [str(t) for t in tags]))
    return tools


def execute(key: str, user_id: str, tool: Tool, arguments: dict) -> dict:
    if tool.blocked:
        raise ComposioError("PageFlow does not run payments or money transfers.")
    data = _request(
        "POST",
        f"/tools/execute/{tool.slug}",
        key,
        timeout=60.0,
        json={"user_id": user_id, "arguments": arguments, "version": "latest"},
    )
    if data.get("successful") is False or data.get("error"):
        raise ComposioError(str(data.get("error") or "The app reported an error.")[:300])
    return data.get("data") or {}


# ----- calendar: name a meeting and its people ---------------------------------

CALENDAR_LIST = Tool("GOOGLECALENDAR_EVENTS_LIST", "List events from the primary calendar", tags=["readOnlyHint"])


def _parse_time(value: str):
    from datetime import datetime

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def pick_event(items: list, now) -> dict | None:
    """The calendar event happening now (or starting within 10 minutes) with its
    title, people and their emails. All-day events and events without others are skipped."""
    from datetime import timedelta

    best = None
    for ev in items or []:
        if not isinstance(ev, dict) or ev.get("status") == "cancelled":
            continue
        start = _parse_time(str((ev.get("start") or {}).get("dateTime") or ""))
        end = _parse_time(str((ev.get("end") or {}).get("dateTime") or ""))
        if start is None or end is None or not (start - timedelta(minutes=10) <= now <= end):
            continue
        people, emails = [], []
        for a in ev.get("attendees") or []:
            if not isinstance(a, dict) or a.get("self") or a.get("resource"):
                continue
            email = str(a.get("email") or "").strip()
            name = str(a.get("displayName") or "").strip() or email.split("@")[0].replace(".", " ").title()
            if name:
                people.append(name)
            if email:
                emails.append(email)
        found = {"title": str(ev.get("summary") or "").strip(), "people": people, "emails": emails, "start": start}
        # Prefer the event that started most recently (back-to-back meetings).
        if best is None or start > best["start"]:
            best = found
    if best is None:
        return None
    best.pop("start")
    return best


def current_event(key: str, user_id: str) -> dict | None:
    """The meeting on the user's Google Calendar right now, or None."""
    from datetime import datetime, timedelta

    now = datetime.now().astimezone()
    data = execute(
        key,
        user_id,
        CALENDAR_LIST,
        {
            "timeMin": (now - timedelta(hours=1)).isoformat(timespec="seconds"),
            "timeMax": (now + timedelta(minutes=15)).isoformat(timespec="seconds"),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 10,
        },
    )
    items = data.get("items")
    if items is None and isinstance(data.get("data"), dict):
        items = data["data"].get("items")
    return pick_event(items or [], now)


# ----- to-do lists: meeting action items ---------------------------------------


def task_calls(app: str, items: list[dict], notes: str = "") -> list[PlannedCall]:
    """Ready-made calls that add each item ({"task", "due"}) to Todoist or Google Tasks.
    The arguments follow the tools' schemas (TODOIST_CREATE_TASK, GOOGLETASKS_INSERT_TASK)."""
    calls = []
    for item in items:
        title, due = item["task"].strip(), str(item.get("due") or "").strip()
        if app == "todoist":
            args: dict = {"content": title}
            if notes:
                args["description"] = notes
            if due:
                args["due_string"] = due.replace("T", " ")  # Todoist reads "2026-12-18 17:00" as local time
            tool = Tool("TODOIST_CREATE_TASK", "Create a Todoist task")
        else:
            args = {"title": title, "tasklist_id": "@default"}
            if notes:
                args["notes"] = notes
            if due:
                args["due"] = due[:10]  # Google Tasks keeps only the date
            tool = Tool("GOOGLETASKS_INSERT_TASK", "Create a Google Tasks task")
        when = f" (due {due.replace('T', ' ')})" if due else ""
        calls.append(PlannedCall(tool, args, f"Add to {display_name(app)}: {title}{when}"))
    return calls


# ----- planning with the language model -----------------------------------------

PLAN_PROMPT = """You turn a user's spoken task into ONE call of an app tool.
Pick the single best tool from the list and fill in its arguments using its JSON schema.
Use the user's contacts for email addresses and names. Use the current date and time for dates.
Write complete, natural text for messages and emails (no placeholders such as [Your Name]).
Never invent IDs you do not know: if a required value is missing, ask for it instead.
Reply with JSON only, one of:
{"tool": "<slug>", "arguments": {...}, "summary": "<one short line saying what will happen, e.g. Send an email to rahul@example.com: Report for tomorrow>"}
{"ask": "<short question for the missing detail>"}"""


def _type_of(spec: dict) -> str:
    """A short type name for one schema property ("string", "array of string" ...)."""
    if not isinstance(spec, dict):
        return "any"
    kind = spec.get("type")
    if not kind and isinstance(spec.get("anyOf"), list):
        kinds = [_type_of(s) for s in spec["anyOf"] if isinstance(s, dict) and s.get("type") != "null"]
        return " or ".join(dict.fromkeys(kinds)) or "any"
    if isinstance(kind, list):
        return " or ".join(k for k in kind if k != "null") or "any"
    if kind == "array":
        return "array of " + _type_of(spec.get("items") or {})
    return str(kind or "any")


def compact_schema(schema: dict, max_chars: int = 3000) -> str:
    """Each argument on one line with its exact type, so a long schema is never
    cut in the middle (a cut-off type made the model send a list for a string)."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return "    (none)"
    required = set(schema.get("required") or [])
    lines = []
    for name, spec in props.items():
        spec = spec if isinstance(spec, dict) else {}
        desc = " ".join(str(spec.get("description") or "").split())[:160]
        need = ", required" if name in required else ""
        lines.append(f"    {name} ({_type_of(spec)}{need}): {desc}".rstrip(": "))
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[:max_chars] + "\n    ..."


def coerce_arguments(args: dict, schema: dict) -> dict:
    """Fix argument types the model got wrong: a one-item list where a string is
    expected, a string where a list is expected, "true" for a boolean."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return args
    fixed = dict(args)
    for name, value in args.items():
        kind = _type_of(props.get(name) or {})
        if kind == "string" and isinstance(value, list):
            items = [str(v) for v in value if v not in (None, "")]
            if not items:
                fixed.pop(name)
                continue
            fixed[name] = items[0]
            # More than one address for a single recipient field: the rest become extra recipients.
            extra = next((k for k in ("extra_recipients", "cc") if k in props and k not in args), None)
            if len(items) > 1 and extra:
                fixed[extra] = items[1:]
            elif len(items) > 1:
                fixed[name] = ", ".join(items)
        elif kind.startswith("array") and isinstance(value, str):
            fixed[name] = [v.strip() for v in value.split(",") if v.strip()] if "@" in value else [value]
        elif kind == "boolean" and isinstance(value, str):
            fixed[name] = value.strip().lower() in ("true", "yes", "1")
        elif kind in ("integer", "number") and isinstance(value, str):
            try:
                fixed[name] = int(value) if kind == "integer" else float(value)
            except ValueError:
                pass
    return fixed


def plan_prompt_input(task: str, tools: list[Tool], contacts: str) -> str:
    from datetime import datetime

    lines = [f"Current local date and time: {datetime.now():%A %d %B %Y, %H:%M}.", f"Task: {task}"]
    if contacts.strip():
        lines.append("User's contacts:\n" + contacts.strip()[:1500])
    lines.append("Tools:")
    for t in tools:
        lines.append(f"- {t.slug}: {t.description[:400]}\n  arguments:\n{compact_schema(t.schema)}")
    return "\n".join(lines)


def parse_plan(raw: str, tools: list[Tool]) -> PlannedCall | str:
    """A PlannedCall, or a question string when a detail is missing."""
    text = raw.strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ComposioError("Could not work out which app action to use.")
    try:
        data = json.loads(match.group(0))
    except ValueError as exc:
        raise ComposioError("Could not work out which app action to use.") from exc
    if data.get("ask"):
        return str(data["ask"])
    by_slug = {t.slug: t for t in tools}
    tool = by_slug.get(str(data.get("tool", "")))
    if tool is None:
        raise ComposioError("No matching action was found in your connected apps.")
    args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
    args = coerce_arguments(args, tool.schema)
    summary = str(data.get("summary") or tool.slug.replace("_", " ").title())
    return PlannedCall(tool, args, summary)


def describe(call: PlannedCall) -> str:
    """Markdown for the approval card: the summary plus the main fields."""
    lines = [f"**{call.summary}**", ""]
    for name, value in call.arguments.items():
        if value in (None, "", [], {}):
            continue
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        shown = str(shown)
        if len(shown) > 400:
            shown = shown[:400] + "..."
        label = name.replace("_", " ").capitalize()
        if "\n" in shown:
            lines.append(f"{label}:\n\n> " + shown.replace("\n", "\n> "))
        else:
            lines.append(f"{label}: {shown}  ")
    lines.append("")
    lines.append(f"<span style='color:#8A8A8E'>{call.tool.slug}</span>")
    return "\n".join(lines)
