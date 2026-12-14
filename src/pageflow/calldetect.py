"""Notice when a call starts, so PageFlow can offer to take notes.

Windows records which apps are using the microphone right now under
HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\microphone
(the same list behind the microphone icon in the taskbar). An entry whose
LastUsedTimeStop is 0 is in use. PageFlow only reads this list; nothing is
recorded until the user presses Take notes.

Desktop call apps count when they use the microphone. A browser counts only
when one of its windows is a call (Meet, Zoom, Teams, Webex ...), because
browsers also use the microphone for voice search and other things.
"""

from __future__ import annotations

import ctypes
import sys

_MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

# exe or package name (lower case, part of the name) -> app name shown to the user
CALL_APPS = {
    "zoom": "Zoom",
    "ms-teams": "Microsoft Teams",
    "msteams": "Microsoft Teams",
    "teams.exe": "Microsoft Teams",
    "whatsapp": "WhatsApp",
    "slack": "Slack",
    "discord": "Discord",
    "skype": "Skype",
    "webex": "Webex",
    "ciscocollab": "Webex",
    "telegram": "Telegram",
    "signal": "Signal",
    "facetime": "FaceTime",
    "gotomeeting": "GoTo Meeting",
    "ringcentral": "RingCentral",
}
BROWSERS = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe", "vivaldi.exe", "arc.exe")
# Window title words that mean a browser tab is a call.
CALL_TITLES = {
    "meet -": "Google Meet",
    "google meet": "Google Meet",
    "zoom meeting": "Zoom",
    "zoom workplace": "Zoom",
    "| microsoft teams": "Microsoft Teams",
    "microsoft teams": "Microsoft Teams",
    "webex": "Webex",
    "whereby": "Whereby",
    "jitsi": "Jitsi",
    "huddle": "Slack",
}


def apps_using_mic() -> list[str]:
    """Names (exe file or package) of the apps using the microphone right now."""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[str] = []

    def walk(path: str) -> None:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                sub = path + "\\" + name
                if name == "NonPackaged":
                    walk(sub)
                    continue
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as entry:
                        start = winreg.QueryValueEx(entry, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(entry, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:
                    found.append(name.split("#")[-1])  # NonPackaged paths use # for \\

    walk(_MIC_KEY)
    return found


def window_titles() -> list[str]:
    """Titles of the visible top-level windows."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    titles: list[str] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def each(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                titles.append(buf.value)
        return True

    user32.EnumWindows(proc(each), 0)
    return titles


def call_app(mic_apps: list[str], titles: list[str]) -> str:
    """The call app that looks active, or "" when there is no call."""
    names = [a.lower() for a in mic_apps]
    for name in names:
        if "pageflow" in name or "python" in name:
            continue  # PageFlow itself
        for part, label in CALL_APPS.items():
            if part in name:
                return label
    if any(name.endswith(BROWSERS) for name in names):
        for title in titles:
            low = title.lower()
            for part, label in CALL_TITLES.items():
                if part in low:
                    return label
    return ""


def detect_call() -> str:
    """The call app in use right now, or ""."""
    try:
        return call_app(apps_using_mic(), window_titles())
    except Exception:
        return ""
