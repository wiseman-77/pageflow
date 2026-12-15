"""Read the text of the focused text box in any app, through Windows UI Automation.

Used to learn from corrections the user makes right after a dictation. Only
reads, never changes anything, and nothing read here leaves the PC.

Plain ctypes calls into the UI Automation COM interfaces (UIAutomationClient.h),
so no extra package is needed. The vtable slots used:
  IUIAutomation:            8 GetFocusedElement
  IUIAutomationElement:    10 GetCurrentPropertyValue, 16 GetCurrentPattern
  IUIAutomationTextPattern: 7 get_DocumentRange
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
