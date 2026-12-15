"""Pointing at things on screen: a glowing ring around a control, a small card
next to it, and the step-by-step guide that moves the ring as the user clicks.

The ring never takes clicks or focus, and both windows are left out of
screenshots (SetWindowDisplayAffinity), so the next look at the screen sees
the app, not PageFlow's own marks. Places are screen rectangles in physical
pixels, as UI Automation reports them; the windows are placed with
SetWindowPos in the same units, so this works at any display scaling.
"""

from __future__ import annotations

import ctypes
import sys
import time

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

ACCENT = QColor("#4F9BFF")
FONT = "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;"
MARGIN = 40  # physical pixels around the ring for its glow and ripple
_WDA_EXCLUDEFROMCAPTURE = 0x11
_HWND_TOPMOST = -1
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040


def _place(widget: QWidget, left: int, top: int, width: int, height: int) -> None:
    """Put a top-level widget at a screen rectangle given in physical pixels."""
    if sys.platform != "win32":
        widget.setGeometry(left, top, width, height)
        return
    hwnd = int(widget.winId())
    ctypes.windll.user32.SetWindowPos(
        ctypes.c_void_p(hwnd), ctypes.c_void_p(_HWND_TOPMOST), left, top, width, height,
        _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
    )


def _hide_from_capture(widget: QWidget) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(widget.winId())), _WDA_EXCLUDEFROMCAPTURE)
        except (AttributeError, OSError):
            pass  # older Windows: the marks may show up in the picture, which is harmless


def monitor_work_area(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int, float]:
    """(left, top, right, bottom, scale) of the work area of the monitor holding `rect`."""
    if sys.platform != "win32":
        return 0, 0, 1920, 1080, 1.0
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", ctypes.c_uint32)]

    user32 = ctypes.windll.user32
    user32.MonitorFromRect.restype = ctypes.c_void_p
    r = wintypes.RECT(*rect)
    mon = user32.MonitorFromRect(ctypes.byref(r), 2)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(info))
    scale = 1.0
    try:
        dx, dy = ctypes.c_uint(), ctypes.c_uint()
        if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            scale = dx.value / 96.0
    except (AttributeError, OSError):
        pass
    w = info.rcWork
    return w.left, w.top, w.right, w.bottom, scale


class RingOverlay(QWidget):
    """A pulsing, glowing ring around a rectangle on screen. Clicks pass through it."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._born = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self.update)

    def ring(self, rect: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = rect
        self.show()
        _hide_from_capture(self)
        _place(self, left - MARGIN, top - MARGIN, right - left + 2 * MARGIN, bottom - top + 2 * MARGIN)
        self._born = time.monotonic()
        self._timer.start()
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt name)
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt name)
        age = time.monotonic() - self._born
        m = MARGIN / max(self.devicePixelRatioF(), 0.5)
        box = QRectF(self.rect()).adjusted(m, m, -m, -m)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        appear = min(1.0, age / 0.22)
        grow = 1 - (1 - appear) ** 3
        # Land from slightly larger, so the eye catches it.
        land = (1 - grow) * 14
        ring = box.adjusted(-4 - land, -4 - land, 4 + land, 4 + land)
        radius = min(12.0, ring.height() / 2)
        # Ripples that leave the ring every 1.4 s.
        for offset in (0.0, 0.7):
            phase = ((age + offset) % 1.4) / 1.4
            spread = phase * (m - 6)
            c = QColor(ACCENT)
            c.setAlphaF(max(0.0, 0.55 * (1 - phase)) * appear)
            p.setPen(QPen(c, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(ring.adjusted(-spread, -spread, spread, spread), radius + spread, radius + spread)
        # Soft glow, then the ring itself.
        for width, alpha in ((12, 0.10), (8, 0.16), (5, 0.24)):
            c = QColor(ACCENT)
            c.setAlphaF(alpha * appear)
            p.setPen(QPen(c, width))
            p.drawRoundedRect(ring, radius, radius)
        c = QColor(ACCENT)
        c.setAlphaF(appear)
        p.setPen(QPen(c, 3))
        fill = QColor(ACCENT)
        fill.setAlphaF(0.08 * appear)
        path = QPainterPath()
        path.addRoundedRect(ring, radius, radius)
        p.fillPath(path, fill)
        p.drawPath(path)
        p.end()


class StepCard(QWidget):
    """The small card beside the ring: a label, or a guide step with Next and Stop."""

    next_clicked = Signal()
    stop_clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("StepCard")
        card.setStyleSheet(
            "#StepCard { background: #1C1C1E; border: 1px solid #3A6FB5; border-radius: 12px; }"
            f"QLabel {{ background: transparent; {FONT} }}"
        )
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 12, 12)
        lay.setSpacing(6)
        self.kicker = QLabel()
        self.kicker.setStyleSheet("color: #7AB8FF; font-size: 11px; font-weight: 600; letter-spacing: 0.5px;")
        lay.addWidget(self.kicker)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.MarkdownText)
        self.text.setStyleSheet("color: #F5F5F5; font-size: 14px;")
        lay.addWidget(self.text)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.hint = QLabel()
        self.hint.setStyleSheet("color: #8A8A8E; font-size: 11px;")
        row.addWidget(self.hint, 1)
        self.stop_btn = self._button("Stop", primary=False)
        self.stop_btn.clicked.connect(self.stop_clicked)
        self.next_btn = self._button("Next", primary=True)
        self.next_btn.setToolTip("Done with this step (for steps without a click)")
        self.next_btn.clicked.connect(self.next_clicked)
        row.addWidget(self.stop_btn)
        row.addWidget(self.next_btn)
        self.buttons = QWidget()
        self.buttons.setLayout(row)
        row.setContentsMargins(0, 2, 0, 0)
        lay.addWidget(self.buttons)

    @staticmethod
    def _button(text: str, primary: bool) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            b.setStyleSheet(
                "QPushButton { background: #F5F5F5; color: #111; border: none; border-radius: 8px;"
                f" padding: 4px 12px; font-weight: 600; {FONT} }}"
                "QPushButton:hover { background: #FFFFFF; } QPushButton:disabled { background: #555; color: #999; }"
            )
        else:
            b.setStyleSheet(
                "QPushButton { background: transparent; color: #F5F5F5; border: 1px solid #3A3A3F;"
                f" border-radius: 8px; padding: 4px 12px; {FONT} }}"
                "QPushButton:hover { background: #2C2C30; }"
            )
        return b

    def set_content(self, kicker: str, text: str, guide: bool, busy: bool = False, hint: str = "") -> None:
        self.kicker.setText(kicker)
        self.kicker.setVisible(bool(kicker))
        self.text.setText(text)
        self.text.setVisible(bool(text))
        self.buttons.setVisible(guide)
        self.next_btn.setEnabled(not busy)
        self.hint.setText(hint)
        width = 340 if guide or len(text) > 40 else max(140, min(340, 60 + 8 * len(text)))
        self.setFixedWidth(width)
        self.adjustSize()

    def place_near(self, rect: tuple[int, int, int, int] | None) -> None:
        """Below the ring when there is room, above it otherwise; bottom right of the screen with no ring."""
        anchor = rect or (0, 0, 1, 1)
        wl, wt, wr, wb, scale = monitor_work_area(anchor)
        w, h = round(self.width() * scale), round(self.height() * scale)
        gap = round(14 * scale)
        if rect is None:
            x, y = wr - w - round(24 * scale), wb - h - round(24 * scale)
        else:
            left, top, right, bottom = rect
            x = (left + right) // 2 - w // 2
            y = bottom + MARGIN // 2 + gap
            if y + h > wb:
                y = top - MARGIN // 2 - gap - h
            if y < wt:  # neither fits: beside it
                y = max(wt, min((top + bottom) // 2 - h // 2, wb - h))
                x = right + gap if right + gap + w <= wr else left - gap - w
        x = max(wl + 8, min(x, wr - w - 8))
        y = max(wt + 8, min(y, wb - h - 8))
        self.show()
        _hide_from_capture(self)
        _place(self, x, y, w, h)

    def physical_rect(self) -> tuple[int, int, int, int] | None:
        if sys.platform != "win32" or not self.isVisible():
            return None
        from ctypes import wintypes

        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(int(self.winId())), ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom


class Pointer(QObject):
    """Shows where to click, and runs the clicks-and-steps part of a guide."""

    advance = Signal()  # the user did the step (clicked somewhere, or pressed Next)
    cancelled = Signal()  # Stop, or Esc

    def __init__(self) -> None:
        super().__init__()
        self.ring = RingOverlay()
        self.card = StepCard()
        self.card.next_clicked.connect(self.advance)
        self.card.stop_clicked.connect(self.cancelled)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)
        self._mouse = None
        self._keys = None
        self._watching = False
        self._click.connect(self._on_click)
        self._esc.connect(self.cancelled)

    _click = Signal(int, int)
    _esc = Signal()

    def point(self, rect: tuple[int, int, int, int], label: str = "", ms: int = 8000) -> None:
        """Ring one thing for a while (an answer to "where is ...?")."""
        self.stop_watching()
        self.ring.ring(rect)
        if label:
            self.card.set_content("", f"**{label}**", guide=False)
            self.card.place_near(rect)
        else:
            self.card.hide()
        self._hide_timer.start(ms)

    def step(self, number: int, text: str, rect: tuple[int, int, int, int] | None, goal: str = "") -> None:
        """Show a guide step: ring the place to click and say what to do."""
        self._hide_timer.stop()
        if rect is not None:
            self.ring.ring(rect)
        else:
            self.ring.hide()
        hint = "Click it to go on" if rect is not None else "Press Next when done"
        kicker = f"STEP {number}" + (f" · {goal.upper()[:40]}" if goal else "")
        self.card.set_content(kicker, text, guide=True, hint=hint + " · Esc stops")
        self.card.place_near(rect)
        self.start_watching()

    def busy(self, number: int, text: str = "Looking at your screen...") -> None:
        self.ring.hide()
        self.card.set_content(f"STEP {number}", text, guide=True, busy=True, hint="Esc stops")
        self.card.place_near(None if not self.card.isVisible() else self.card.physical_rect())

    def finish(self, text: str, ms: int = 6000) -> None:
        self.stop_watching()
        self.ring.hide()
        self.card.set_content("DONE", text, guide=False)
        self.card.place_near(None)
        self._hide_timer.start(ms)

    def hide(self) -> None:
        self.stop_watching()
        self._hide_timer.stop()
        self.ring.hide()
        self.card.hide()

    # Watching for the user's click (and Esc) while a guide step is shown.

    def start_watching(self) -> None:
        if self._watching:
            return
        self._watching = True
        try:
            from pynput import keyboard, mouse

            def on_click(x, y, button, pressed):
                if pressed and button == mouse.Button.left:
                    self._click.emit(int(x), int(y))

            def on_press(key):
                if key == keyboard.Key.esc:
                    self._esc.emit()

            self._mouse = mouse.Listener(on_click=on_click)
            self._mouse.start()
            self._keys = keyboard.Listener(on_press=on_press)
            self._keys.start()
        except Exception:
            self._mouse = self._keys = None  # Next and Stop still work

    def stop_watching(self) -> None:
        self._watching = False
        for listener in (self._mouse, self._keys):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
        self._mouse = self._keys = None

    def _on_click(self, x: int, y: int) -> None:
        if not self._watching or not self.card.next_btn.isEnabled():
            return
        card = self.card.physical_rect()
        if card and card[0] <= x <= card[2] and card[1] <= y <= card[3]:
            return  # a click on the card's own buttons
        self.advance.emit()
