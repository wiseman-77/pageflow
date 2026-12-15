"""Read the text of the focused text box in any app, through Windows UI Automation.

Used to learn from corrections the user makes right after a dictation, and to
read the selected text for a command without going through the clipboard.
Only reads, never changes anything.

Plain ctypes calls into the UI Automation COM interfaces (UIAutomationClient.h),
so no extra package is needed. The vtable slots used:
  IUIAutomation:            8 GetFocusedElement
  IUIAutomationElement:    10 GetCurrentPropertyValue, 16 GetCurrentPattern
  IUIAutomationTextPattern: 5 GetSelection, 7 get_DocumentRange
  IUIAutomationTextRangeArray: 3 get_Length, 4 GetElement
  IUIAutomationTextRange:  12 GetText
  IUnknown:                 2 Release
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_CLSID_CUIAutomation = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
_IID_IUIAutomation = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
_UIA_ValueValuePropertyId = 30045
_UIA_IsPasswordPropertyId = 30019
_UIA_TextPatternId = 10014
_UIA_ControlTypePropertyId = 30003
_UIA_FrameworkIdPropertyId = 30024
_UIA_EditControlTypeId = 50004
_UIA_DocumentControlTypeId = 50030
# Frameworks whose text boxes report their selection faithfully, so an empty
# selection there really means nothing is selected. Others (browsers, Electron)
# sometimes report none when there is one, so PageFlow checks with Ctrl+C.
_TRUSTED_FRAMEWORKS = {"Win32", "WPF", "XAML", "DirectUI", "WinForm"}
_VT_I4 = 3
_VT_BSTR = 8
_VT_BOOL = 11
_MAX_CHARS = 20000


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


class _VARIANT(ctypes.Structure):
    # vt, three reserved words, then the value (a BSTR pointer, a short for VT_BOOL, ...).
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("r1", ctypes.c_ushort),
        ("r2", ctypes.c_ushort),
        ("r3", ctypes.c_ushort),
        ("value", ctypes.c_void_p),
        ("extra", ctypes.c_void_p),
    ]


def _guid(text: str) -> _GUID:
    g = _GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    return g


def _call(obj: ctypes.c_void_p, slot: int, *args: tuple) -> int:
    """Call method number `slot` of a COM object and return its HRESULT.
    Each argument is (ctypes type, value); out-parameters are passed as addresses."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *[t for t, _ in args])
    return proto(vtable[slot])(obj, *[v for _, v in args])


def _out(obj) -> tuple:
    return (ctypes.c_void_p, ctypes.addressof(obj))


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])(obj)


def _bstr(var: _VARIANT) -> str:
    if var.vt != _VT_BSTR or not var.value:
        return ""
    return ctypes.wstring_at(var.value)


def focused_text() -> str | None:
    """The text in the focused text box, or None when it cannot be read
    (no text box, a password field, or an app that does not support UI Automation).
    Call from any thread; COM is set up for the call."""
    if sys.platform != "win32":
        return None
    ole32, oleaut32 = ctypes.oledll.ole32, ctypes.windll.oleaut32
    try:
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    except OSError:
        pass  # already initialized on this thread, perhaps in another mode: fine
    automation = ctypes.c_void_p()
    element = ctypes.c_void_p()
    pattern = ctypes.c_void_p()
    text_range = ctypes.c_void_p()
    try:
        clsid, iid = _guid(_CLSID_CUIAutomation), _guid(_IID_IUIAutomation)
        ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(automation))
        hr = _call(automation, 8, _out(element))
        if hr != 0 or not element:
            return None
        var = _VARIANT()
        _call(element, 10, (ctypes.c_int, _UIA_IsPasswordPropertyId), _out(var))
        if var.vt == _VT_BOOL and ctypes.c_short(var.value or 0).value != 0:
            return None  # never read password boxes
        var = _VARIANT()
        hr = _call(element, 10, (ctypes.c_int, _UIA_ValueValuePropertyId), _out(var))
        value = _bstr(var) if hr == 0 else ""
        if var.vt == _VT_BSTR and var.value:
            oleaut32.SysFreeString(ctypes.c_void_p(var.value))
        if value:
            return value[:_MAX_CHARS]
        # Rich editors (Word, browsers' rich text boxes) expose a text pattern instead.
        hr = _call(element, 16, (ctypes.c_int, _UIA_TextPatternId), _out(pattern))
        if hr != 0 or not pattern:
            return None
        hr = _call(pattern, 7, _out(text_range))
        if hr != 0 or not text_range:
            return None
        bstr = ctypes.c_void_p()
        hr = _call(text_range, 12, (ctypes.c_int, _MAX_CHARS), _out(bstr))
        if hr != 0 or not bstr:
            return None
        try:
            return ctypes.wstring_at(bstr.value)
        finally:
            oleaut32.SysFreeString(bstr)
    except OSError:
        return None
    finally:
        for obj in (text_range, pattern, element, automation):
            _release(obj)
        try:
            ole32.CoUninitialize()
        except OSError:
            pass


def selected_text() -> str | None:
    """The selected text in the focused control, read without the clipboard.

    Returns the text when something is selected, "" when the control says for
    certain that nothing is, and None when it cannot tell (then copy with Ctrl+C).
    Never reads password boxes."""
    if sys.platform != "win32":
        return None
    ole32, oleaut32 = ctypes.oledll.ole32, ctypes.windll.oleaut32
    try:
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    except OSError:
        pass
    automation = ctypes.c_void_p()
    element = ctypes.c_void_p()
    pattern = ctypes.c_void_p()
    ranges = ctypes.c_void_p()
    text_range = ctypes.c_void_p()
    try:
        clsid, iid = _guid(_CLSID_CUIAutomation), _guid(_IID_IUIAutomation)
        ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(automation))
        if _call(automation, 8, _out(element)) != 0 or not element:
            return None
        var = _VARIANT()
        _call(element, 10, (ctypes.c_int, _UIA_IsPasswordPropertyId), _out(var))
        if var.vt == _VT_BOOL and ctypes.c_short(var.value or 0).value != 0:
            return None
        if _call(element, 16, (ctypes.c_int, _UIA_TextPatternId), _out(pattern)) != 0 or not pattern:
            return None
        if _call(pattern, 5, _out(ranges)) != 0 or not ranges:
            return None
        count = ctypes.c_int()
        if _call(ranges, 3, (ctypes.c_void_p, ctypes.addressof(count))) != 0:
            return None
        parts = []
        for i in range(min(count.value, 20)):
            text_range = ctypes.c_void_p()
            if _call(ranges, 4, (ctypes.c_int, i), _out(text_range)) != 0 or not text_range:
                continue
            bstr = ctypes.c_void_p()
            if _call(text_range, 12, (ctypes.c_int, _MAX_CHARS), _out(bstr)) == 0 and bstr:
                parts.append(ctypes.wstring_at(bstr.value))
                oleaut32.SysFreeString(bstr)
            _release(text_range)
            text_range = ctypes.c_void_p()
        text = "\n".join(p for p in parts if p)
        if text.strip():
            return text[:_MAX_CHARS]
        # Nothing selected: trust that only from text boxes known to report it right.
        var = _VARIANT()
        _call(element, 10, (ctypes.c_int, _UIA_ControlTypePropertyId), _out(var))
        control = ctypes.c_int(var.value or 0).value if var.vt == _VT_I4 else 0
        var = _VARIANT()
        _call(element, 10, (ctypes.c_int, _UIA_FrameworkIdPropertyId), _out(var))
        framework = _bstr(var)
        if var.vt == _VT_BSTR and var.value:
            oleaut32.SysFreeString(ctypes.c_void_p(var.value))
        if control in (_UIA_EditControlTypeId, _UIA_DocumentControlTypeId) and framework in _TRUSTED_FRAMEWORKS:
            return ""
        return None
    except OSError:
        return None
    finally:
        for obj in (text_range, ranges, pattern, element, automation):
            _release(obj)
        try:
            ole32.CoUninitialize()
        except OSError:
            pass


def foreground_window() -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def corrected_span(pasted: str, field: str) -> str | None:
    """The part of the field's text that is the pasted dictation as the user left
    it (maybe with fixes), or None when it cannot be found any more."""
    import difflib

    pasted, field = pasted.strip(), field.replace("\r\n", "\n").replace("\r", "\n")
    if len(pasted) < 4 or not field.strip():
        return None
    if pasted in field:
        return pasted  # unchanged
    # Look near the best anchor: the longest stretch of the dictation still in the field.
    matcher = difflib.SequenceMatcher(None, pasted, field, autojunk=False)
    blocks = [b for b in matcher.get_matching_blocks() if b.size >= 3]
    if not blocks:
        return None
    anchor = max(blocks, key=lambda b: b.size)
    start = max(0, anchor.b - anchor.a - 40)
    end = min(len(field), anchor.b + (len(pasted) - anchor.a) + 40)
    window = field[start:end]
    sub = difflib.SequenceMatcher(None, pasted, window, autojunk=False)
    inner = [b for b in sub.get_matching_blocks() if b.size >= 2]
    if not inner:
        return None
    first, last = inner[0], inner[-1]
    # Stretch to the dictation's own start and end, then to whole words.
    lo = max(0, first.b - first.a)
    hi = min(len(window), last.b + last.size + (len(pasted) - last.a - last.size))
    while lo > 0 and window[lo - 1].isalnum():
        lo -= 1
    while hi < len(window) and window[hi].isalnum():
        hi += 1
    span = window[lo:hi].strip()
    ratio = difflib.SequenceMatcher(None, pasted.lower(), span.lower(), autojunk=False).ratio()
    return span if ratio >= 0.6 else None


# Listing the controls in a window, so PageFlow can point at the exact button it
# talks about. One FindAllBuildCache call fetches every control with the few
# properties needed, which is much faster than asking for each one separately.
# IUIAutomation:        6 ElementFromHandle, 18 get_ControlViewCondition, 20 CreateCacheRequest
# IUIAutomationCacheRequest: 3 AddProperty
# IUIAutomationElement: 8 FindAllBuildCache, cached getters 53 ControlType, 55 Name,
#                       67 IsPassword, 70 IsOffscreen, 75 BoundingRectangle
# (slots read from the type library in UIAutomationCore.dll)
_UIA_BoundingRectanglePropertyId = 30001
_UIA_NamePropertyId = 30005
_UIA_IsOffscreenPropertyId = 30022
_TreeScope_Descendants = 4

# Control types worth naming to the model, with a short word for each.
CONTROL_TYPES = {
    50000: "button", 50002: "checkbox", 50003: "dropdown", 50004: "text box", 50005: "link",
    50007: "list item", 50011: "menu item", 50012: "progress", 50013: "radio", 50015: "slider",
    50018: "tab", 50019: "tab item", 50020: "text", 50024: "tree item", 50029: "cell",
    50030: "document", 50031: "split button", 50034: "header", 50035: "header item", 50010: "menu",
    50026: "group", 50021: "toolbar", 50033: "pane", 50016: "spinner",
}
# Types the model may point at (the rest are only read for their text).
_CLICKABLE = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50015, 50019, 50024, 50029,
              50031, 50035, 50016, 50030}
_CONTAINERS = {50026, 50021, 50033, 50010, 50018}


class Control:
    """One control in a window: its kind, name and place on screen (physical pixels)."""

    __slots__ = ("kind", "name", "left", "top", "right", "bottom", "clickable")

    def __init__(self, kind: str, name: str, rect: tuple[int, int, int, int], clickable: bool) -> None:
        self.kind, self.name, self.clickable = kind, name, clickable
        self.left, self.top, self.right, self.bottom = rect

    def __repr__(self) -> str:
        return f"Control({self.kind!r}, {self.name!r}, {(self.left, self.top, self.right, self.bottom)})"


def window_controls(hwnd: int, limit: int = 400) -> list[Control]:
    """The named, visible controls inside window `hwnd`, top to bottom. Empty when
    the app does not support UI Automation. Password boxes are left out."""
    if sys.platform != "win32" or not hwnd:
        return []
    ole32, oleaut32 = ctypes.oledll.ole32, ctypes.windll.oleaut32
    try:
        ole32.CoInitializeEx(None, 2)
    except OSError:
        pass
    automation, root, condition, cache, found = (ctypes.c_void_p() for _ in range(5))
    out: list[Control] = []
    try:
        clsid, iid = _guid(_CLSID_CUIAutomation), _guid(_IID_IUIAutomation)
        ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(automation))
        if _call(automation, 6, (ctypes.c_void_p, hwnd), _out(root)) != 0 or not root:
            return []
        if _call(automation, 18, _out(condition)) != 0 or not condition:
            return []
        if _call(automation, 20, _out(cache)) != 0 or not cache:
            return []
        for prop in (_UIA_NamePropertyId, _UIA_ControlTypePropertyId, _UIA_BoundingRectanglePropertyId,
                     _UIA_IsOffscreenPropertyId, _UIA_IsPasswordPropertyId):
            _call(cache, 3, (ctypes.c_int, prop))
        hr = _call(root, 8, (ctypes.c_int, _TreeScope_Descendants), (ctypes.c_void_p, condition.value),
                   (ctypes.c_void_p, cache.value), _out(found))
        if hr != 0 or not found:
            return []
        count = ctypes.c_int()
        _call(found, 3, (ctypes.c_void_p, ctypes.addressof(count)))
        for i in range(min(count.value, 3000)):
            el = ctypes.c_void_p()
            if _call(found, 4, (ctypes.c_int, i), _out(el)) != 0 or not el:
                continue
            try:
                ctype = ctypes.c_int()
                _call(el, 53, (ctypes.c_void_p, ctypes.addressof(ctype)))
                kind = CONTROL_TYPES.get(ctype.value)
                if kind is None or ctype.value in _CONTAINERS and ctype.value != 50018:
                    continue
                flag = ctypes.c_int()
                _call(el, 70, (ctypes.c_void_p, ctypes.addressof(flag)))
                if flag.value:
                    continue  # scrolled out of view
                _call(el, 67, (ctypes.c_void_p, ctypes.addressof(flag)))
                if flag.value:
                    continue  # never describe password boxes
                rect = wintypes.RECT()
                _call(el, 75, (ctypes.c_void_p, ctypes.addressof(rect)))
                if rect.right - rect.left < 3 or rect.bottom - rect.top < 3:
                    continue
                bstr = ctypes.c_void_p()
                name = ""
                if _call(el, 55, (ctypes.c_void_p, ctypes.addressof(bstr))) == 0 and bstr.value:
                    name = ctypes.wstring_at(bstr.value)
                    oleaut32.SysFreeString(bstr)
                name = " ".join(name.split())[:120]
                if not name:
                    continue
                out.append(Control(kind, name, (rect.left, rect.top, rect.right, rect.bottom), ctype.value in _CLICKABLE))
            finally:
                _release(el)
            if len(out) >= limit:
                break
    except OSError:
        return out
    finally:
        for obj in (found, cache, condition, root, automation):
            _release(obj)
        try:
            ole32.CoUninitialize()
        except OSError:
            pass
    out.sort(key=lambda c: (c.top // 8, c.left))
    return out
