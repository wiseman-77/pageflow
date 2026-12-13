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


class GlobalHotkeyManager:
    """Listens for a global hotkey in hold-to-talk or toggle mode."""

    def __init__(
        self,
        hotkey: str,
        trigger_mode: TriggerMode,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_toggle: Callable[[], None],
    ) -> None:
        self._target_keys = parse_hotkey(hotkey)
        self._trigger_mode: TriggerMode = trigger_mode
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_toggle = on_toggle

        self._pressed: set[str] = set()
        # Trigger keys whose key-down was swallowed and whose key-up must be too.
        self._swallowed: set[str] = set()
        self._combo_active = False
        self._lock = threading.Lock()
        self._listener: keyboard.Listener | None = None

    @property
    def _trigger_keys(self) -> set[str]:
        """Non-modifier keys of the hotkey; these are hidden from other apps."""
        return self._target_keys - MODIFIER_TOKENS

    def update_config(self, hotkey: str, trigger_mode: TriggerMode) -> None:
        with self._lock:
            self._target_keys = parse_hotkey(hotkey)
            self._trigger_mode = trigger_mode
            self._combo_active = False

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
        fire_start = False
        fire_toggle = False
        mask_menu = False
        with self._lock:
            self._pressed.add(token)
            # Treat right_alt as also satisfying 'alt' if user configured alt+space
            effective = set(self._pressed)
            if "right_alt" in effective:
                effective.add("alt")

            if not self._combo_active and self._target_keys.issubset(effective):
                self._combo_active = True
                mask_menu = bool(effective & {"alt", "win"})
                if self._trigger_mode == "hold":
                    fire_start = True
                else:
                    fire_toggle = True

            # Swallow the trigger key while the combo is held, including
            # auto-repeat key-downs after a modifier has been let go.
            swallow = token in self._trigger_keys and (
                self._combo_active or token in self._swallowed
            )
            if swallow:
                self._swallowed.add(token)

        if mask_menu:
            _send_menu_mask_key()
        if fire_start:
            self._on_start()
        elif fire_toggle:
            self._on_toggle()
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

            if self._combo_active and not self._target_keys.issubset(effective):
                self._combo_active = False
                if self._trigger_mode == "hold":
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


def paste_text_to_active_window(text: str, auto_paste: bool = True, restore_clipboard: bool = False) -> None:
    """Copy text to clipboard and optionally simulate Ctrl+V into the active window."""
    if not text:
        return

    previous_clipboard = None
    if restore_clipboard and auto_paste:
        try:
            previous_clipboard = pyperclip.paste()
        except Exception:
            previous_clipboard = None

    pyperclip.copy(text)

    if not auto_paste:
        return

    # Brief delay so Windows clipboard settles and any trigger keys are released.
    time.sleep(0.06)
    controller = keyboard.Controller()
    for mod in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.shift, keyboard.Key.ctrl):
        try:
            controller.release(mod)
        except Exception:
            pass

    time.sleep(0.02)
    with controller.pressed(keyboard.Key.ctrl):
        controller.press("v")
        controller.release("v")

    if restore_clipboard and previous_clipboard is not None:
        time.sleep(0.18)
        try:
            pyperclip.copy(previous_clipboard)
        except Exception:
            pass
