"""Start PageFlow when the user signs in to Windows.

Writes a value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run that
launches PageFlow.exe with --background, so it starts quietly in the tray
instead of opening the dashboard. Only the packaged exe is registered: a
source checkout has no stable executable to point at.
"""

from __future__ import annotations

import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "PageFlow"
BACKGROUND_FLAG = "--background"


def is_supported() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def launch_command(executable: str | None = None) -> str:
    exe = executable or sys.executable
    return f'"{exe}" {BACKGROUND_FLAG}'


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return False
    # Count it as on only if it points at this exe (an old build elsewhere does not count).
    return not is_supported() or str(value) == launch_command()


def set_enabled(enabled: bool) -> None:
    """Add or remove the Run entry. Raises OSError if the registry refuses."""
    if not is_supported():
        raise OSError("Start with Windows is only available in the installed app.")
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
