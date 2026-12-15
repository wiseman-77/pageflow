"""Global hotkey listener and clipboard auto-paste for Windows."""

from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable

import pyperclip
from pynput import keyboard

from .config import TriggerMode

IS_WINDOWS = sys.platform == "win32"

MODIFIER_TOKENS = frozenset({"ctrl", "alt", "shift", "right_alt", "win"})

# Windows low-level keyboard hook messages and flags.
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105
_LLKHF_INJECTED = 0x10

# Unassigned virtual key sent while Alt or Win is held when the hotkey fires, so
# releasing Alt does not open the menu bar and releasing Win does not open Start.
_VK_MENU_MASK = 0xE8

_VK_TOKENS = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "right_alt",
    0x5B: "win", 0x5C: "win",
    0x20: "space",
    0x77: "f8", 0x78: "f9", 0x79: "f10", 0x7A: "f11", 0x7B: "f12",
}


def vk_to_token(vk: int) -> str | None:
    """Map a Windows virtual-key code to the same tokens as normalize_key."""
    token = _VK_TOKENS.get(vk)
    if token:
        return token
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk).lower()
    return None


def normalize_key(key: keyboard.Key | keyboard.KeyCode) -> str | None:
    """Normalize a pynput key into a canonical token."""
    if isinstance(key, keyboard.Key):
        mapping = {
            keyboard.Key.ctrl: "ctrl",
            keyboard.Key.ctrl_l: "ctrl",
            keyboard.Key.ctrl_r: "ctrl",
            keyboard.Key.alt: "alt",
            keyboard.Key.alt_l: "alt",
            keyboard.Key.alt_r: "right_alt",
            keyboard.Key.alt_gr: "right_alt",
            keyboard.Key.shift: "shift",
            keyboard.Key.shift_l: "shift",
            keyboard.Key.shift_r: "shift",
            keyboard.Key.space: "space",
            keyboard.Key.f8: "f8",
            keyboard.Key.f9: "f9",
            keyboard.Key.f10: "f10",
            keyboard.Key.f11: "f11",
            keyboard.Key.f12: "f12",
            keyboard.Key.cmd: "win",
            keyboard.Key.cmd_l: "win",
            keyboard.Key.cmd_r: "win",
        }
        return mapping.get(key)
    if isinstance(key, keyboard.KeyCode):
        if key.char:
            return key.char.lower()
        if key.vk == 32:
            return "space"
    return None


def parse_hotkey(hotkey_str: str) -> set[str]:
    """Parse a hotkey string like 'ctrl+space' into a set of canonical tokens."""
    parts = [p.strip().lower() for p in hotkey_str.split("+") if p.strip()]
    return set(parts) if parts else {"ctrl", "space"}


def parse_optional_hotkey(hotkey_str: str) -> set[str]:
    """Like parse_hotkey, but an empty string means no shortcut (turned off)."""
    return parse_hotkey(hotkey_str) if hotkey_str.strip() else set()


class GlobalHotkeyManager:
    """Listens for the dictation hotkey and the optional command hotkey,
    in hold-to-talk or toggle mode.

    A mode hotkey may contain the dictation hotkey (ctrl+win+alt over
    ctrl+win). Adding the extra key while dictation is held switches that
    recording to the mode through its start callback.
    """

    MODES = ("command", "ask")

    def __init__(
        self,
        hotkey: str,
        trigger_mode: TriggerMode,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_toggle: Callable[[], None],
        command_hotkey: str = "",
        on_command_start: Callable[[], None] | None = None,
        on_command_toggle: Callable[[], None] | None = None,
        ask_hotkey: str = "",
        on_ask_start: Callable[[], None] | None = None,
        on_ask_toggle: Callable[[], None] | None = None,
    ) -> None:
        self._target_keys = parse_hotkey(hotkey)
        self._trigger_mode: TriggerMode = trigger_mode
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_toggle = on_toggle
        noop: Callable[[], None] = lambda: None
        self._mode_callbacks: dict[str, tuple[Callable[[], None], Callable[[], None]]] = {
            "command": (on_command_start or noop, on_command_toggle or noop),
            "ask": (on_ask_start or noop, on_ask_toggle or noop),
        }
        self._mode_keys: dict[str, set[str]] = {}
        self._set_mode_keys({"command": command_hotkey, "ask": ask_hotkey})

        self._pressed: set[str] = set()
        # Trigger keys whose key-down was swallowed and whose key-up must be too.
        self._swallowed: set[str] = set()
        self._combo_active = False
        # The mode whose hotkey is held right now, if any.
        self._active_mode: str | None = None
        # The mode the current press started (or switched to); None for dictation.
        self._session_mode: str | None = None
        self._lock = threading.Lock()
        self._listener: keyboard.Listener | None = None

    def _set_mode_keys(self, hotkeys: dict[str, str]) -> None:
        """A mode shortcut equal to the dictation one, or to an earlier mode's, is ignored."""
        taken = [self._target_keys]
        for mode in self.MODES:
            keys = parse_optional_hotkey(hotkeys.get(mode, ""))
            if keys in taken:
                keys = set()
            self._mode_keys[mode] = keys
            if keys:
                taken.append(keys)

    @property
    def _trigger_keys(self) -> set[str]:
        """Non-modifier keys of the active hotkeys; these are hidden from other apps."""
        keys: set[str] = set()
        if self._combo_active:
            keys |= self._target_keys
        if self._active_mode is not None:
            keys |= self._mode_keys[self._active_mode]
        return keys - MODIFIER_TOKENS

    def update_config(
        self,
        hotkey: str,
        trigger_mode: TriggerMode,
        command_hotkey: str | None = None,
        ask_hotkey: str | None = None,
    ) -> None:
        with self._lock:
            self._target_keys = parse_hotkey(hotkey)
            current = {m: "+".join(sorted(k)) for m, k in self._mode_keys.items()}
            if command_hotkey is not None:
                current["command"] = command_hotkey
            if ask_hotkey is not None:
                current["ask"] = ask_hotkey
            self._set_mode_keys(current)
            self._trigger_mode = trigger_mode
            self._combo_active = False
            self._active_mode = None

    def start(self) -> None:
        if self._listener is not None:
            return
        if IS_WINDOWS:
            # Track keys inside the low-level hook so the hotkey's trigger key
            # (e.g. Space in ctrl+space) can be swallowed before apps see it.
            self._listener = keyboard.Listener(win32_event_filter=self._win32_event_filter)
        else:
            self._listener = keyboard.Listener(
                on_press=self._handle_press,
                on_release=self._handle_release,
            )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def _win32_event_filter(self, msg: int, data: Any) -> bool:
        """pynput win32 hook filter: handle hotkey state, swallow trigger keys."""
        token = vk_to_token(int(data.vkCode))
        if token is None:
            return True

        if msg in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
            swallow = self._press_token(token)
        elif msg in (_WM_KEYUP, _WM_SYSKEYUP):
            swallow = self._release_token(token)
        else:
            return True

        injected = bool(int(data.flags) & _LLKHF_INJECTED)
        if swallow and not injected and self._listener is not None:
            self._listener.suppress_event()
        # Already handled here; do not dispatch to on_press/on_release.
        return False

    def _handle_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        token = normalize_key(key)
        if token:
            self._press_token(token)

    def _handle_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        token = normalize_key(key)
        if token:
            self._release_token(token)

    def _press_token(self, token: str) -> bool:
        """Record a key press. Return True if the key should be hidden from apps."""
        fire: Callable[[], None] | None = None
        mask_menu = False
        with self._lock:
            self._pressed.add(token)
            # Treat right_alt as also satisfying 'alt' if user configured alt+space
            effective = set(self._pressed)
            if "right_alt" in effective:
                effective.add("alt")
            hold = self._trigger_mode == "hold"

            matches = [
                m for m, keys in self._mode_keys.items() if keys and keys.issubset(effective)
            ]
            if matches and self._active_mode is None:
                # A mode wins over dictation when both match; the longest shortcut wins between modes.
                mode = max(matches, key=lambda m: len(self._mode_keys[m]))
                self._active_mode = mode
                self._session_mode = mode
                if self._target_keys.issubset(effective):
                    self._combo_active = True
                mask_menu = bool(effective & {"alt", "win"})
                on_mode_start, on_mode_toggle = self._mode_callbacks[mode]
                fire = on_mode_start if hold else on_mode_toggle
            elif not self._combo_active and self._active_mode is None and self._target_keys.issubset(effective):
                self._combo_active = True
                self._session_mode = None
                mask_menu = bool(effective & {"alt", "win"})
                fire = self._on_start if hold else self._on_toggle

            # Swallow the trigger key while the combo is held, including
            # auto-repeat key-downs after a modifier has been let go.
            swallow = token in self._trigger_keys or token in self._swallowed
            if swallow:
                self._swallowed.add(token)

        if mask_menu:
            _send_menu_mask_key()
        if fire is not None:
            fire()
        return swallow

    def _release_token(self, token: str) -> bool:
        """Record a key release. Return True if the key should be hidden from apps."""
        fire_stop = False
        with self._lock:
            self._pressed.discard(token)
            swallow = token in self._swallowed
            self._swallowed.discard(token)
            effective = set(self._pressed)
            if "right_alt" in effective:
                effective.add("alt")

            hold = self._trigger_mode == "hold"
            if self._active_mode is not None and not self._mode_keys[self._active_mode].issubset(effective):
                self._active_mode = None
                fire_stop = hold
            if self._combo_active and not self._target_keys.issubset(effective):
                self._combo_active = False
                # After a command or ask recording, the dictation keys still
                # held do not stop anything again.
                if hold and self._session_mode is None:
                    fire_stop = True

        if fire_stop:
            self._on_stop()
        return swallow


def _send_menu_mask_key() -> None:
    """Tap an unassigned key so a later Alt release does not open a menu bar."""

    def _tap() -> None:
        try:
            keyboard.Controller().tap(keyboard.KeyCode.from_vk(_VK_MENU_MASK))
        except Exception:
            pass

    # Inject from a separate thread rather than inside the keyboard hook.
    threading.Thread(target=_tap, daemon=True).start()


_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, left and right Win


def wait_for_modifiers_released(timeout: float = 0.6) -> None:
    """Wait until the user lets go of Shift, Ctrl, Alt and Win, so an injected
    shortcut is not mixed with keys still held from the hotkey."""
    if not IS_WINDOWS:
        return
    import ctypes

    user32 = ctypes.windll.user32
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in _MODIFIER_VKS):
            return
        time.sleep(0.02)


# Console windows: Ctrl+C there stops the running program instead of copying.
_TERMINAL_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "mintty", "PuTTY", "VirtualConsoleClass"}


def foreground_window_class() -> str:
    if not IS_WINDOWS:
        return ""
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def copy_selected_text(timeout: float = 0.3) -> tuple[str, str | None]:
    """Copy the selection in the active window with Ctrl+C.

    Returns (selected_text, previous_clipboard). selected_text is "" when
    nothing is selected. The caller restores previous_clipboard afterwards.
    In a terminal nothing is copied, because Ctrl+C would stop its program.
    """
    try:
        previous: str | None = pyperclip.paste()
    except Exception:
        previous = None
    # First ask the app itself (UI Automation): no keystroke, no clipboard, no waiting.
    try:
        from .uia import selected_text

        direct = selected_text()
    except Exception:
        direct = None
    if direct is not None:
        return direct, previous
    if foreground_window_class() in _TERMINAL_CLASSES:
        return "", previous
    wait_for_modifiers_released()
    try:
        pyperclip.copy("")
    except Exception:
        return "", previous

    controller = keyboard.Controller()
    for mod in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.shift, keyboard.Key.ctrl):
        try:
            controller.release(mod)
        except Exception:
            pass
    time.sleep(0.01)
    seq = _clipboard_sequence()
    with controller.pressed(keyboard.Key.ctrl):
        controller.press("c")
        controller.release("c")

    # Apps answer Ctrl+C within a few ms. Poll often, and read as soon as the clipboard changes;
    # with nothing selected it never changes, so the wait is kept short.
    deadline = time.monotonic() + timeout
    selected = ""
    while time.monotonic() < deadline:
        time.sleep(0.01)
        if seq is not None and _clipboard_sequence() == seq:
            continue
        try:
            selected = pyperclip.paste()
        except Exception:
            selected = ""
        if selected:
            break
    return selected, previous


def _clipboard_sequence() -> int | None:
    """Windows' clipboard change counter (None off Windows)."""
    if not IS_WINDOWS:
        return None
    import ctypes

    return int(ctypes.windll.user32.GetClipboardSequenceNumber())


def paste_text_to_active_window(
    text: str,
    auto_paste: bool = True,
    restore_clipboard: bool = False,
    previous_clipboard: str | None = None,
) -> None:
    """Copy text to clipboard and optionally simulate Ctrl+V into the active window.

    previous_clipboard, when given, is put back on the clipboard after pasting
    (command mode passes what was there before it copied the selection).
    """
    if not text:
        return

    if previous_clipboard is not None:
        restore_clipboard = True
    elif restore_clipboard and auto_paste:
        try:
            previous_clipboard = pyperclip.paste()
        except Exception:
            previous_clipboard = None

    pyperclip.copy(text)

    if not auto_paste:
        return

    # Wait only while trigger keys are still held, then a short settle for the clipboard.
    wait_for_modifiers_released(0.3)
    time.sleep(0.012)
    controller = keyboard.Controller()
    for mod in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.shift, keyboard.Key.ctrl):
        try:
            controller.release(mod)
        except Exception:
            pass

    with controller.pressed(keyboard.Key.ctrl):
        controller.press("v")
        controller.release("v")

    if restore_clipboard and previous_clipboard is not None:
        # Put the old clipboard back once the app has read the paste, without blocking the caller.
        def restore(old: str = previous_clipboard) -> None:
            try:
                pyperclip.copy(old)
            except Exception:
                pass

        timer = threading.Timer(0.3, restore)
        timer.daemon = True
        timer.start()
