"""Safe PC actions for the command shortcut ("open WhatsApp", "search YouTube
for a song", "find my resume", "message a friend on WhatsApp").

The model only picks actions from this fixed list and fills in their values;
PageFlow runs them, up to MAX_STEPS in a row. Nothing here deletes files,
sends messages, shuts down or runs arbitrary commands: WhatsApp messages are
only drafted, and the user presses Enter to send.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, quote_plus, urlparse

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000

ACTION_PREFIX = "ACTION"

# Spoken folder names and their Windows shell folder names.
FOLDERS = {
    "downloads": "Downloads",
    "documents": "Personal",
    "desktop": "Desktop",
    "pictures": "My Pictures",
    "photos": "My Pictures",
    "music": "My Music",
    "videos": "My Video",
    "home": "Profile",
}

MEDIA_KEYS = {"play_pause", "next", "previous", "stop"}
VOLUME_CHANGES = {"up", "down", "mute"}
# Each volume key press moves Windows volume by 2%.
DEFAULT_VOLUME_STEPS = 5

# Most steps run for one spoken request ("open Notepad and write a poem").
MAX_STEPS = 4
MAX_WAIT_SEC = 5.0

# Search pages for "search <site> for <query>". {q} is the URL-encoded query.
SITE_SEARCH = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "images": "https://www.google.com/search?tbm=isch&q={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "amazon": "https://www.amazon.in/s?k={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "github": "https://github.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "x": "https://x.com/search?q={q}",
    "twitter": "https://x.com/search?q={q}",
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "chatgpt": "https://chatgpt.com/?q={q}",
    "perplexity": "https://www.perplexity.ai/search?q={q}",
}
SITE_ALIASES = {"yt": "youtube", "google images": "images", "google maps": "maps", "wiki": "wikipedia", "stack overflow": "stackoverflow"}

ACTION_HELP = """PC actions you can run (instead of answering):
- {"action": "open_app", "name": "<app name, e.g. WhatsApp, Chrome, Spotify, Calculator>"}
- {"action": "open_url", "url": "<website address>"}
- {"action": "site_search", "site": "<youtube | google | images | maps | amazon | flipkart | wikipedia | github | reddit | x | linkedin | stackoverflow | netflix | spotify | chatgpt | perplexity | any website domain>", "query": "<what to search>"}
  (use this for "go to YouTube and search X", "play X on YouTube", "find X on Amazon")
- {"action": "web_search", "query": "<what to search on Google>"}
- {"action": "find_file", "query": "<words from the file name>", "type": "any" | "document" | "pdf" | "image" | "video" | "audio" | "presentation" | "spreadsheet" | "folder", "open": true | false}
  (searches the user's own files. "open": true ONLY when they say open/show/play it; for find, search
  or "where is", use false so they get a list to pick from)
- {"action": "whatsapp_message", "contact": "<name or phone number>", "text": "<the message to draft>"}
  (opens the chat with the message typed; the user presses Enter to send)
- {"action": "type_text", "text": "<text to type into the window in front>"}
- {"action": "wait", "seconds": <0.5-5>}
- {"action": "media", "key": "play_pause" | "next" | "previous" | "stop"}
- {"action": "volume", "change": "up" | "down" | "mute", "steps": <1-25, optional>}
- {"action": "open_folder", "folder": "downloads" | "documents" | "desktop" | "pictures" | "music" | "videos" | "home"}
- {"action": "lock_pc"}
For a request with several steps, reply with a JSON list of up to 4 actions, for example
"open Notepad and write a poem about rain":
ACTION [{"action": "open_app", "name": "Notepad"}, {"action": "wait", "seconds": 2}, {"action": "type_text", "text": "<the poem>"}]"""


class ActionError(RuntimeError):
    pass


@dataclass
class ActionResult:
    message: str  # short note for the pill
    popup: str = ""  # markdown to show in the answer popup (file results, hints)
    popup_title: str = ""


# ----- parsing ----------------------------------------------------------------


def parse_actions(text: str) -> list[dict] | None:
    """The actions in an ACTION reply (one object or a list), else None."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").removeprefix("json").strip()
    if not stripped.upper().startswith(ACTION_PREFIX):
        return None
    match = re.search(r"[\[{].*[\]}]", stripped, flags=re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    items = data if isinstance(data, list) else [data]
    steps = [d for d in items if isinstance(d, dict) and isinstance(d.get("action"), str)]
    return steps[:MAX_STEPS] or None


def parse_action(text: str) -> dict | None:
    """The first action of an ACTION reply, else None."""
    steps = parse_actions(text)
    return steps[0] if steps else None


# ----- installed apps ---------------------------------------------------------

_apps_lock = threading.Lock()
_apps: dict[str, str] | None = None  # lower-case name -> AppID
_display: dict[str, str] = {}  # lower-case name -> name as shown in the Start menu


def _load_start_apps() -> dict[str, str]:
    """Name -> AppID for every app in the Start menu (Get-StartApps)."""
    if not IS_WINDOWS:
        return {}
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        data = json.loads(out.stdout.decode("utf-8", errors="replace") or "[]")
    except Exception:
        return {}
    if isinstance(data, dict):
        data = [data]
    apps: dict[str, str] = {}
    for item in data:
        name, app_id = item.get("Name"), item.get("AppID")
        if name and app_id:
            key = str(name).strip().lower()
            apps.setdefault(key, str(app_id))
            _display.setdefault(key, str(name).strip())
    return apps


def preload_apps() -> None:
    """Read the Start menu on a background thread so the first "open" is quick."""

    def run() -> None:
        global _apps
        apps = _load_start_apps()
        with _apps_lock:
            _apps = apps

    threading.Thread(target=run, name="pageflow-apps", daemon=True).start()


def _installed_apps(refresh: bool = False) -> dict[str, str]:
    global _apps
    with _apps_lock:
        if _apps is not None and not refresh:
            return _apps
    apps = _load_start_apps()
    with _apps_lock:
        _apps = apps
    return apps


_NOISE = re.compile(r"\b(app|application|the|desktop|program)\b")
# Common spoken short names that are not part of the Start menu name.
ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code", "calc": "calculator", "ms word": "word"}


def find_app(name: str, apps: dict[str, str]) -> tuple[str, str] | None:
    """Best Start menu match for a spoken app name: (display name, AppID)."""
    wanted = _NOISE.sub("", name.lower()).strip()
    wanted = ALIASES.get(wanted, wanted)
    if not wanted or not apps:
        return None
    if wanted in apps:
        return wanted, apps[wanted]
    # Uninstall and helper entries are never the app the user means.
    names = [n for n in apps if not re.search(r"uninstall|readme|help|setup|update", n)]
    for n in sorted(names, key=len):
        if n.startswith(wanted) or n.replace(" ", "") == wanted.replace(" ", ""):
            return n, apps[n]
    for n in sorted(names, key=len):
        if re.search(rf"\b{re.escape(wanted)}\b", n):
            return n, apps[n]
    close = difflib.get_close_matches(wanted, names, n=1, cutoff=0.75)
    if close:
        return close[0], apps[close[0]]
    return None


# ----- running ----------------------------------------------------------------


def _explorer(target: str) -> None:
    subprocess.Popen(["explorer.exe", target], creationflags=CREATE_NO_WINDOW)


def _open_app(name: str) -> str:
    name = name.strip()
    if not name:
        raise ActionError("Which app should I open?")
    match = find_app(name, _installed_apps()) or find_app(name, _installed_apps(refresh=True))
    if match is not None:
        display, app_id = match
        _explorer(f"shell:AppsFolder\\{app_id}")
        return f"Opening {_display.get(display, display)}"
    # Not in the Start menu: let Windows try its registered app names (chrome, notepad).
    try:
        os.startfile(name)  # type: ignore[attr-defined]
    except OSError:
        raise ActionError(f"Couldn't find an app called “{name}”") from None
    return f"Opening {name}"


def normalize_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, flags=re.IGNORECASE):
        url = "https://" + url
    parsed = urlparse(url)
    host = parsed.hostname or ""
    try:
        parsed.port  # raises ValueError for "javascript:alert(1)" read as host:port
    except ValueError:
        host = ""
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host)
    ):
        raise ActionError("That doesn't look like a website address")
    return url


def _tap(key: object, times: int = 1) -> None:
    from pynput import keyboard

    controller = keyboard.Controller()
    for _ in range(times):
        controller.tap(key)


def run_actions(steps: list[dict], contacts: dict[str, str] | None = None) -> ActionResult:
    """Run up to MAX_STEPS actions in order. The last result (or the first one
    with a popup) is returned."""
    result = ActionResult("Done")
    for i, step in enumerate(steps[:MAX_STEPS]):
        if i:
            time.sleep(0.3)  # let the previous window open and take focus
        step_result = run_action(step, contacts)
        if step_result.popup or not result.popup:
            result = step_result
    return result


def run_action(action: dict, contacts: dict[str, str] | None = None) -> ActionResult:
    """Run one action from the fixed list."""
    kind = str(action.get("action", "")).lower()

    if kind == "site_search":
        return ActionResult(_site_search(str(action.get("site", "")), str(action.get("query", ""))))

    if kind == "find_file":
        return find_file_action(
            str(action.get("query", "")), str(action.get("type", "any")), bool(action.get("open", False))
        )

    if kind == "whatsapp_message":
        return whatsapp_draft(str(action.get("contact", "")), str(action.get("text", "")), contacts or {})

    if kind == "type_text":
        text = str(action.get("text", ""))
        if not text.strip():
            raise ActionError("Nothing to type")
        from .hotkey import paste_text_to_active_window

        paste_text_to_active_window(text, auto_paste=True, restore_clipboard=True)
        return ActionResult("Typed")

    if kind == "wait":
        try:
            seconds = float(action.get("seconds", 1))
        except (TypeError, ValueError):
            seconds = 1.0
        time.sleep(max(0.2, min(MAX_WAIT_SEC, seconds)))
        return ActionResult("Done")

    return ActionResult(_run_simple(kind, action))


def _run_simple(kind: str, action: dict) -> str:
    if kind == "open_app":
        return _open_app(str(action.get("name", "")))

    if kind == "open_url":
        url = normalize_url(str(action.get("url", "")))
        webbrowser.open(url)
        return f"Opening {urlparse(url).netloc.removeprefix('www.')}"

    if kind == "web_search":
        query = str(action.get("query", "")).strip()
        if not query:
            raise ActionError("What should I search for?")
        webbrowser.open(f"https://www.google.com/search?q={quote_plus(query)}")
        return "Searching Google"

    if kind == "media":
        from pynput import keyboard

        key = str(action.get("key", "play_pause"))
        if key not in MEDIA_KEYS:
            raise ActionError("Unknown media control")
        keys = {
            "play_pause": keyboard.Key.media_play_pause,
            "next": keyboard.Key.media_next,
            "previous": keyboard.Key.media_previous,
            "stop": keyboard.Key.media_stop,
        }
        _tap(keys[key])
        return {"play_pause": "Play / pause", "next": "Next track", "previous": "Previous track", "stop": "Stopped"}[key]

    if kind == "volume":
        from pynput import keyboard

        change = str(action.get("change", "")).lower()
        if change not in VOLUME_CHANGES:
            raise ActionError("Unknown volume change")
        if change == "mute":
            _tap(keyboard.Key.media_volume_mute)
            return "Mute on / off"
        try:
            steps = int(action.get("steps") or DEFAULT_VOLUME_STEPS)
        except (TypeError, ValueError):
            steps = DEFAULT_VOLUME_STEPS
        steps = max(1, min(25, steps))
        key = keyboard.Key.media_volume_up if change == "up" else keyboard.Key.media_volume_down
        _tap(key, steps)
        return f"Volume {change}"

    if kind == "open_folder":
        folder = str(action.get("folder", "")).lower().strip()
        shell_name = FOLDERS.get(folder)
        if shell_name is None:
            raise ActionError("I can open Downloads, Documents, Desktop, Pictures, Music, Videos or Home")
        _explorer(f"shell:{shell_name}")
        return f"Opening {folder.title()}"

    if kind == "lock_pc":
        if IS_WINDOWS:
            import ctypes

            ctypes.windll.user32.LockWorkStation()
        return "Locking your PC"

    raise ActionError("I can't do that yet")


# ----- site search -----------------------------------------------------------


def site_search_url(site: str, query: str) -> str:
    site_key = site.strip().lower().removeprefix("www.").rstrip("/")
    site_key = SITE_ALIASES.get(site_key, site_key)
    for suffix in (".com", ".in", ".org"):
        if site_key.removesuffix(suffix) in SITE_SEARCH:
            site_key = site_key.removesuffix(suffix)
            break
    template = SITE_SEARCH.get(site_key)
    if template:
        q = quote(query.strip()) if "{q}" in template and "/search/" in template else quote_plus(query.strip())
        return template.format(q=q)
    # Any other site: a Google search limited to that site.
    domain = urlparse(normalize_url(site_key)).hostname or site_key
    return SITE_SEARCH["google"].format(q=quote_plus(f"site:{domain} {query.strip()}"))


def _has_protocol(scheme: str) -> bool:
    if not IS_WINDOWS:
        return False
    import winreg

    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme))
        return True
    except OSError:
        return False


def _site_search(site: str, query: str) -> str:
    if not query.strip():
        raise ActionError("What should I search for?")
    if not site.strip():
        site = "google"
    if site.strip().lower().removesuffix(".com") == "spotify" and _has_protocol("spotify"):
        # The Spotify app is installed: search there instead of the web player.
        os.startfile("spotify:search:" + quote(query.strip()))  # type: ignore[attr-defined]
        return "Searching Spotify"
    webbrowser.open(site_search_url(site, query))
    name = SITE_ALIASES.get(site.lower(), site.lower()).removesuffix(".com")
    pretty = {"youtube": "YouTube", "x": "X", "github": "GitHub", "linkedin": "LinkedIn"}.get(name, name.title())
    return f"Searching {pretty}"


# ----- files -----------------------------------------------------------------

FILE_TYPES = {
    "document": {".doc", ".docx", ".pdf", ".txt", ".rtf", ".odt", ".md"},
    "pdf": {".pdf"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".svg"},
    "video": {".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"},
    "presentation": {".ppt", ".pptx", ".key", ".odp"},
    "spreadsheet": {".xls", ".xlsx", ".csv", ".ods"},
}
MAX_FILE_RESULTS = 8
# Folders skipped by the slow search (when Windows Search is off).
_SKIP_DIRS = {
    "appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin", ".cache",
    "site-packages", "dist-packages", ".vscode", ".idea", ".npm", ".nuget", ".gradle", ".cargo",
    "build", "dist", "target", "vendor", "bower_components", ".next", ".expo",
}


def _search_words(query: str) -> list[str]:
    words = re.findall(r"[\w\-]+", query.lower())
    noise = {"my", "the", "a", "an", "file", "files", "called", "named", "folder", "document", "of", "for"}
    return [w for w in words if w not in noise][:5]


def _windows_search(words: list[str], kind: str) -> list[str] | None:
    """Ask the Windows Search index (fast). None when it is unavailable."""
    if not IS_WINDOWS or not words:
        return None
    home = str(Path.home()).replace("\\", "/").replace("'", "''")
    terms = " AND ".join(
        f"System.FileName LIKE '%{w.replace(chr(39), chr(39) * 2).replace('%', '').replace('_', '[_]')}%'"
        for w in words
    )
    if kind == "folder":
        terms += " AND System.Kind = 'folder'"
    sql = (
        f"SELECT TOP 150 System.ItemPathDisplay FROM SYSTEMINDEX WHERE SCOPE='file:{home}' AND {terms} "
        "ORDER BY System.DateModified DESC"
    )
    script = (
        "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$c=New-Object -ComObject ADODB.Connection;$r=New-Object -ComObject ADODB.Recordset;"
        "$c.Open(\"Provider=Search.CollatorDSO;Extended Properties='Application=Windows';\");"
        f"$r.Open(\"{sql}\",$c);"
        "while(-not $r.EOF){$r.Fields.Item('System.ItemPathDisplay').Value;$r.MoveNext()}"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return [line.strip() for line in out.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]


def _walk_search(words: list[str], kind: str, time_limit: float = 5.0) -> list[str]:
    """Slow fallback: walk the usual user folders by name."""
    home = Path.home()
    roots = [home / n for n in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")]
    found: list[str] = []
    deadline = time.monotonic() + time_limit
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
            names = dirnames if kind == "folder" else filenames
            for name in names:
                low = name.lower()
                if all(w in low for w in words):
                    found.append(os.path.join(dirpath, name))
            if time.monotonic() > deadline or len(found) >= 200:
                return found
    return found


def rank_files(paths: list[str], words: list[str], kind: str) -> list[str]:
    """Keep the wanted type and put the closest names first (newest first on ties)."""
    exts = FILE_TYPES.get(kind)
    out = []
    for path in dict.fromkeys(paths):
        p = Path(path)
        if exts is not None and p.suffix.lower() not in exts:
            continue
        parts = {part.lower() for part in p.parts[:-1]}
        if parts & _SKIP_DIRS or any(part.startswith(".") for part in parts):
            continue  # program and developer folders, not the user's own files
        stem = p.stem.lower()
        score = sum(1 for w in words if w in stem) * 10 - len(stem) / 50
        if stem == " ".join(words) or stem.replace("_", " ").replace("-", " ") == " ".join(words):
            score += 20
        out.append((score, path))
    out.sort(key=lambda t: -t[0])  # stable: keeps newest first within a score
    return [path for _, path in out]


def search_files(query: str, kind: str = "any") -> list[str]:
    words = _search_words(query)
    if not words:
        raise ActionError("Which file should I look for?")
    kind = kind.lower() if kind.lower() in FILE_TYPES or kind.lower() == "folder" else "any"
    paths = _windows_search(words, kind)
    if not paths:
        paths = _walk_search(words, kind)
    return rank_files(paths, words, kind)[:MAX_FILE_RESULTS]


def _file_link(path: str) -> str:
    p = Path(path)
    url = p.as_uri()
    parent = p.parent.name or str(p.parent)
    return f"- [{p.name}]({url}) (in {parent})"


def find_file_action(query: str, kind: str = "any", open_it: bool = False) -> ActionResult:
    results = search_files(query, kind)
    if not results:
        raise ActionError(f"No files found for \u201c{query}\u201d")
    if open_it and len(results) >= 1:
        best = results[0]
        os.startfile(best)  # type: ignore[attr-defined]
        if len(results) == 1:
            return ActionResult(f"Opening {Path(best).name}")
        others = "\n".join(_file_link(p) for p in results[1:])
        return ActionResult(
            f"Opening {Path(best).name}",
            popup=f"Opened **{Path(best).name}**. Other matches:\n\n{others}",
            popup_title=f"Files matching \u201c{query}\u201d",
        )
    listing = "\n".join(_file_link(p) for p in results)
    return ActionResult(
        f"Found {len(results)} file{'s' if len(results) != 1 else ''}",
        popup=f"Click a file to open it.\n\n{listing}",
        popup_title=f"Files matching \u201c{query}\u201d",
    )


# ----- WhatsApp --------------------------------------------------------------


def parse_contacts(text: str) -> dict[str, str]:
    """Lines like "Asha: +91 98765 43210" -> {"asha": "919876543210"}."""
    contacts: dict[str, str] = {}
    for line in text.splitlines():
        name, sep, number = line.partition(":")
        if not sep:
            name, sep, number = line.partition("=")
        digits = re.sub(r"\D", "", number)
        if name.strip() and 8 <= len(digits) <= 15:
            contacts[name.strip().lower()] = digits
    return contacts


def find_contact(name: str, contacts: dict[str, str]) -> str | None:
    wanted = name.strip().lower()
    if not wanted or not contacts:
        return None
    if wanted in contacts:
        return contacts[wanted]
    first = wanted.split()[0]
    for key in contacts:
        if key.split() and key.split()[0] == first:
            return contacts[key]  # a first name finds the full saved name
    close = difflib.get_close_matches(wanted, list(contacts), n=1, cutoff=0.8)
    return contacts[close[0]] if close else None


def whatsapp_draft(contact: str, text: str, contacts: dict[str, str]) -> ActionResult:
    """Open WhatsApp with the message typed in. It is never sent automatically."""
    text = text.strip()
    if not text:
        raise ActionError("What should the message say?")
    digits = re.sub(r"\D", "", contact)
    number = digits if 8 <= len(digits) <= 15 else find_contact(contact, contacts)
    if number:
        url = f"whatsapp://send?phone={number}&text={quote(text)}"
        message = f"Message ready for {contact.strip() or number}. Press Enter to send"
        popup = ""
    else:
        # Unknown name: WhatsApp opens its chat picker with the message ready.
        url = f"whatsapp://send?text={quote(text)}"
        message = "Pick the chat in WhatsApp"
        popup = (
            f"I don't have a number for **{contact.strip() or 'that contact'}**, so WhatsApp asks which chat "
            "to use. Pick it, then press Enter to send.\n\nTip: save their number on the Ask page to skip this."
        )
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except OSError:
        webbrowser.open("https://web.whatsapp.com/send?" + url.split("?", 1)[1])
    return ActionResult(message, popup=popup, popup_title="WhatsApp" if popup else "")
