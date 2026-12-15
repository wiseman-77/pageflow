"""Write dictation in a different style depending on the app you are typing in.

The app in front is read when the dictation shortcut is pressed. A rule such as
"WhatsApp: casual" matches the program's file name or the window title (so
"Gmail" matches a browser tab). The style goes into the transcription prompt,
and the casual and code styles also drop the full stop at the end in code,
which covers the offline model too.
"""

from __future__ import annotations

import sys

STYLES = {
    "formal": "Formal",
    "casual": "Casual",
    "code": "Code",
}

STYLE_HINTS = {
    "formal": "Full sentences, proper grammar",
    "casual": "Relaxed, no full stop at the end",
    "code": "Exact names, no full stop",
}

# Styles PageFlow can apply itself after a live transcript (see finish()), saving a model call.
LOCAL_STYLES = {"casual"}

STYLE_RULES = {
    "formal": (
        "Style: the text goes into a work email or document. Write it in a polished, professional tone with "
        "complete sentences and correct grammar; no slang. Keep the speaker's meaning and do not add content."
    ),
    "casual": (
        "Style: the text goes into a chat app. Keep it natural and relaxed, the way people text: light "
        "punctuation and no full stop after the last sentence. Keep the speaker's words."
    ),
    "code": (
        "Style: the text goes into a code editor or terminal. Write technical terms, file names, commands and "
        "identifiers exactly (camelCase, snake_case, dots, slashes, brackets), use digits, and add no full stop "
        "at the end."
    ),
}

# Names shown in the app picker -> parts of a program file name or window title.
KNOWN_APPS = {
    "WhatsApp": ["whatsapp"],
    "Slack": ["slack"],
    "Discord": ["discord"],
    "Telegram": ["telegram"],
    "Microsoft Teams": ["ms-teams", "msteams", "teams.exe"],
    "Gmail": ["gmail"],
    "Outlook": ["outlook"],
    "Word": ["winword"],
    "Google Docs": ["google docs"],
    "Notion": ["notion"],
    "VS Code": ["code.exe", "visual studio code"],
    "Cursor": ["cursor.exe"],
    "Terminal": ["windowsterminal", "powershell", "cmd.exe"],
    "ChatGPT": ["chatgpt"],
    "Notepad": ["notepad"],
}

DEFAULT_RULES = [
    {"app": "WhatsApp", "style": "casual"},
    {"app": "VS Code", "style": "code"},
]


def clean(rules: object) -> list[dict]:
    out: list[dict] = []
    if not isinstance(rules, list):
        return out
    for rule in rules:
        if isinstance(rule, dict) and str(rule.get("app") or "").strip() and rule.get("style") in STYLES:
            out.append({"app": str(rule["app"]).strip(), "style": rule["style"]})
    return out


def foreground_app() -> tuple[str, str]:
    """(program file name, window title) of the window in front, lower case."""
    if sys.platform != "win32":
        return "", ""
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        try:
            size = wintypes.DWORD(1024)
            path = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                exe = path.value.replace("/", "\\").rsplit("\\", 1)[-1]
        finally:
            kernel32.CloseHandle(handle)
    return exe.lower(), title.lower()


def style_for(rules: object, exe: str, title: str) -> str:
    """The style of the first rule that matches the app, or "" for the normal style."""
    exe, title = exe.lower(), title.lower()
    for rule in clean(rules):
        name = rule["app"]
        parts = KNOWN_APPS.get(name) or [name.lower()]
        for part in parts:
            if part and (part in exe or part in title):
                return rule["style"]
    return ""


def finish(text: str, style: str) -> str:
    """Last touches the prompt alone cannot guarantee (and the offline model never sees)."""
    if style in ("casual", "code"):
        stripped = text.rstrip()
        if stripped.endswith(".") and not stripped.endswith("..") and "\n" not in stripped.strip():
            return stripped[:-1]
    return text
