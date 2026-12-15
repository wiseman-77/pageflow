"""Looking at the screen: capture what the user sees, describe its controls to the
model, and read back where to point.

A screenshot is taken only when the user asks about their screen. It goes to
the user's own AI provider with the question and is never saved. Together with
the picture the model gets the names and places of the window's controls (read
through UI Automation, see uia.window_controls), so it can read exact words and
point at a real button ("POINT: #12") instead of guessing pixels.

Replies use a few plain lines the model adds after its answer:
  POINT: #12 | Export        point at control 12 (or "POINT: 640,320" in picture pixels)
  GUIDE: add a pivot table   the start of a step-by-step guide
  STEP: Click Insert.        what to do now, in a guide
  DONE: That's it.           the guide is finished
"""

from __future__ import annotations

import ctypes
import re
import sys
from dataclasses import dataclass, field

from . import uia

# Pictures wider than this are scaled down. Text stays readable at this size,
# and the control list carries the exact words anyway.
MAX_WIDTH = 1600
SMALL_WIDTH = 1280  # used when UI Automation already lists plenty of the window's text
MAX_CONTROLS = 220

SCREEN_PROMPT = """You help the user with what is on their screen. The picture shows what they see right now.
Below the question you get a list of the window's controls: number, kind, name, and the box it fills in the
picture (left, top, right, bottom in picture pixels). Names in the list are exact; prefer them to reading
small text in the picture. Never guess at text you cannot read.

Answer the question directly and briefly. For an error, say what it means and the most likely fix in a few steps.
Simple markdown is fine; no tables or headings.

Pointing: when the user asks where something is, what to click, or how to do something that starts on this
screen, end your answer with one line
POINT: #<number of the control> | <one or two words naming it>
Use a control from the list whenever one fits. Only if none fits, give the spot in picture pixels:
POINT: <x>,<y> | <name>
Never point when the question is only about reading or explaining what is shown.

Guiding: when the user asks how to do something that takes several clicks or screens ("how do I ...",
"walk me through", "guide me", "show me how"), do not write all the steps. Reply only with
GUIDE: <the goal in a few words>
STEP: <the first thing to do, one short sentence, naming the button or menu in bold>
POINT: #<number> | <name>
PageFlow shows that step on screen and asks you for the next one after the user does it."""

GUIDE_PROMPT = """You are guiding the user, one step at a time, to reach a goal in the app on their screen.
The picture shows the screen now, after the steps already done. Below you get the goal, the steps done
so far, and a list of the window's controls: number, kind, name, and the box it fills in the picture.

If no steps are done yet, start from what is on the screen now.
Look at the screen and give only the next step:
STEP: <what to do now, one short sentence, naming the button or menu in bold>
POINT: #<number of the control> | <one or two words naming it>
(or POINT: <x>,<y> | <name> in picture pixels when no control in the list fits; leave POINT out when the
step is typing or a key press with nothing to click).
If the last step did not work (the screen did not change as expected), say what to do instead.
When the goal is reached, reply only with
DONE: <one short, friendly line saying it is done>"""


@dataclass
class Shot:
    """A screenshot and where it came from (screen rectangle in physical pixels)."""

    jpeg: bytes
    left: int
    top: int
    width: int
    height: int
    image_width: int
    image_height: int
    controls: list[uia.Control] = field(default_factory=list)

    @property
    def scale(self) -> float:
        """Picture pixels per screen pixel."""
        return self.image_width / self.width if self.width else 1.0

    def control_box(self, c: uia.Control) -> tuple[int, int, int, int]:
        s = self.scale
        return (
            round((c.left - self.left) * s),
            round((c.top - self.top) * s),
            round((c.right - self.left) * s),
            round((c.bottom - self.top) * s),
        )

    def listed(self) -> list[uia.Control]:
        """The controls inside the picture, as numbered in the model's list."""
        inside = []
        for c in self.controls:
            l, t, r, b = self.control_box(c)
            if r <= 0 or b <= 0 or l >= self.image_width or t >= self.image_height:
                continue
            inside.append(c)
        if len(inside) > MAX_CONTROLS:
            # Keep everything clickable first, then as much text as fits, still in screen order.
            keep = {id(c) for c in inside if c.clickable}
            for c in inside:
                if len(keep) >= MAX_CONTROLS:
                    break
                keep.add(id(c))
            inside = [c for c in inside if id(c) in keep][:MAX_CONTROLS]
        return inside


def controls_text(shot: Shot) -> str:
    """The numbered control list for the prompt."""
    lines = []
    for i, c in enumerate(shot.listed(), 1):
        l, t, r, b = shot.control_box(c)
        name = c.name.replace('"', "'")
        lines.append(f'#{i} {c.kind} "{name}" {max(0, l)},{max(0, t)},{r},{b}')
    head = f"Picture size: {shot.image_width}x{shot.image_height} pixels."
    if not lines:
        return head + "\nNo control list for this window: read the picture."
    return head + "\nControls in the window:\n" + "\n".join(lines)


# Capturing.

def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    from ctypes import wintypes

    rect = wintypes.RECT()
    # The visible frame (without the invisible resize border), in physical pixels.
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
    return rect.left, rect.top, rect.right, rect.bottom


def _monitor_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """The whole monitor the window is on (or the one under the mouse)."""
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", ctypes.c_uint32)]

    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    if hwnd:
        monitor = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
    else:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        monitor = user32.MonitorFromPoint(pt, 2)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not monitor or not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
        return None
    r = info.rcMonitor
    return r.left, r.top, r.right, r.bottom


def _grab(left: int, top: int, width: int, height: int):
    """What is on screen in this rectangle (physical pixels), as a QImage."""
    from PySide6.QtGui import QImage

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, 0x00CC0020 | 0x40000000)  # SRCCOPY|CAPTUREBLT

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]

        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth, header.biHeight = width, -height  # top-down rows
        header.biPlanes, header.biBitCount = 1, 32
        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0):
            return None
        return QImage(buffer.raw, width, height, width * 4, QImage.Format.Format_RGB32).copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


def _jpeg(image, max_width: int) -> tuple[bytes, int, int]:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt

    if image.width() > max_width:
        image = image.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "JPEG", 85)
    buf.close()
    return bytes(data.data()), image.width(), image.height()


def capture(hwnd: int, whole_screen: bool = False, with_controls: bool = True) -> Shot | None:
    """Capture the window `hwnd` (or its whole monitor) with the window's controls. None when it fails."""
    if sys.platform != "win32":
        return None
    rect = _monitor_rect(hwnd) if whole_screen or not hwnd else _window_rect(hwnd)
    if rect is None:
        return None
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width < 40 or height < 40:
        return None
    image = _grab(left, top, width, height)
    if image is None:
        return None
    controls = uia.window_controls(hwnd) if with_controls and hwnd else []
    # With plenty of the window's words in the list, a smaller picture is enough (and faster).
    words = sum(len(c.name) for c in controls)
    jpeg, iw, ih = _jpeg(image, SMALL_WIDTH if words > 600 else MAX_WIDTH)
    return Shot(jpeg, left, top, width, height, iw, ih, controls)


# Reading the reply.

@dataclass
class ScreenReply:
    answer: str = ""  # what to show in the popup (protocol lines removed)
    point: tuple[int, int, int, int] | None = None  # screen rectangle to ring, physical pixels
    label: str = ""  # the name of what is pointed at
    goal: str = ""  # set when the model starts a guide
    step: str = ""  # the step to do now, in a guide
    done: str = ""  # the closing line when a guide is finished


_LINE = re.compile(r"^\s*(POINT|GUIDE|STEP|DONE)\s*:\s*(.*?)\s*$", re.MULTILINE | re.IGNORECASE)


def visible_text(raw: str) -> str:
    """The reply without its protocol lines (for showing while it streams in).
    A last line that may still grow into one of them is held back."""
    text = _LINE.sub("", raw)
    head, _, last = text.rpartition("\n")
    word = last.strip().upper()
    if word and any(k.startswith(word[: len(k)]) for k in ("POINT:", "GUIDE:", "STEP:", "DONE:")):
        text = head
    return text.strip()


def is_guide(raw: str) -> bool:
    return bool(re.match(r"\s*(GUIDE|STEP|DONE)\b", raw, re.IGNORECASE))


def parse_reply(raw: str, shot: Shot | None) -> ScreenReply:
    out = ScreenReply()
    for m in _LINE.finditer(raw):
        key, value = m.group(1).upper(), m.group(2).strip()
        if key == "GUIDE":
            out.goal = value
        elif key == "STEP":
            out.step = value
        elif key == "DONE":
            out.done = value or "Done."
        elif key == "POINT" and shot is not None and out.point is None:
            target, _, label = value.partition("|")
            out.label = label.strip().strip('"')
            out.point = resolve_point(target.strip(), shot)
            if out.point is not None and not out.label:
                out.label = _control_name(target.strip(), shot)
    out.answer = _LINE.sub("", raw).strip()
    return out


def _control_name(target: str, shot: Shot) -> str:
    m = re.fullmatch(r"#?(\d+)", target)
    listed = shot.listed()
    if m and 1 <= int(m.group(1)) <= len(listed):
        return listed[int(m.group(1)) - 1].name[:40]
    return ""


def resolve_point(target: str, shot: Shot) -> tuple[int, int, int, int] | None:
    """The screen rectangle (physical pixels) for "#12" or "x,y" (picture pixels)."""
    listed = shot.listed()
    m = re.fullmatch(r"#\s*(\d+)", target) or (re.fullmatch(r"(\d+)", target) if listed else None)
    if m:
        n = int(m.group(1))
        if 1 <= n <= len(listed):
            c = listed[n - 1]
            return c.left, c.top, c.right, c.bottom
        return None
    m = re.fullmatch(r"\(?\s*(\d+(?:\.\d+)?)\s*[, ]\s*(\d+(?:\.\d+)?)\s*\)?", target)
    if not m:
        return None
    x, y = float(m.group(1)), float(m.group(2))
    if not (0 <= x <= shot.image_width and 0 <= y <= shot.image_height):
        return None
    sx = shot.left + x / shot.scale
    sy = shot.top + y / shot.scale
    half = round(22 / max(shot.scale, 0.1))  # a small ring around a guessed spot
    return round(sx - half), round(sy - half), round(sx + half), round(sy + half)


def guide_input(goal: str, done: list[str], shot: Shot) -> str:
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(done, 1)) or "(none yet)"
    return f"Goal: {goal}\nSteps done so far:\n{steps}\n\n{controls_text(shot)}"


def question_input(question: str, shot: Shot, earlier: str = "") -> str:
    return f"{earlier}Question: {question}\n\n{controls_text(shot)}"
