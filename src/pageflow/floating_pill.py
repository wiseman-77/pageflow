"""Always-on-top, non-focus-stealing floating dictation pill (Wispr Flow style).

Idle, the pill is a tiny outlined capsule. While listening or transcribing it
snaps open into a black capsule with a row of dots that react to your voice.
Messages (errors, hints) appear in a separate card beside the pill.
"""

from __future__ import annotations

import math
from typing import Literal

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QGuiApplication, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QWidget

from .config import LanguageMode

PillState = Literal["idle", "recording", "processing", "done", "error"]
Orientation = Literal["horizontal", "vertical"]

LANG_LABELS: dict[LanguageMode, str] = {
    "auto": "Auto",
    "english": "English",
    "hindi": "Hindi",
    "hinglish": "Hinglish",
}

# Capsule sizes (long side x short side), measured from the reference recording.
IDLE_LONG, IDLE_SHORT = 46.0, 10.0
OPEN_LONG, OPEN_SHORT = 92.0, 36.0
WINDOW_MARGIN = 6
DOT_COUNT = 10
DOT_SIZE = 2.6
DOT_SPACING = 5.4
# The pill turns vertical when its centre is this close to a side of the screen.
EDGE_DOCK_DISTANCE = 90
EDGE_GAP = 6
DRAG_THRESHOLD = 4

FONT = "font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif;"


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


class MessageCard(QWidget):
    """Black rounded card shown beside the pill for errors and hints."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._accent = QColor("#EF4444")
        self._show_dot = True

        layout = QHBoxLayout(self)
        layout.setContentsMargins(30, 10, 14, 10)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(260)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.label)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(
        self,
        text: str,
        kind: Literal["error", "info", "success"],
        pill_rect: QRect,
        orientation: Orientation,
        duration_ms: int = 0,
    ) -> None:
        colors = {"error": "#EF4444", "info": "#A3A3A3", "success": "#2DD4BF"}
        self._accent = QColor(colors[kind])
        self._show_dot = kind != "info"
        left = 30 if self._show_dot else 14
        self.layout().setContentsMargins(left, 10, 14, 10)
        text_color = "#F5F5F5" if kind != "info" else "#D4D4D4"
        self.label.setStyleSheet(f"color: {text_color}; {FONT} font-size: 12px; background: transparent;")
        self.label.setText(text)
        # Use up to the max width before wrapping, instead of wrapping early.
        longest = max((self.label.fontMetrics().horizontalAdvance(line) for line in text.splitlines()), default=0)
        self.label.setMinimumWidth(min(260, longest + 4))
        self.adjustSize()
        self.move(self._position_for(pill_rect, orientation))
        self.show()
        self.raise_()
        self.update()
        if duration_ms > 0:
            self._hide_timer.start(duration_ms)
        else:
            self._hide_timer.stop()

    def _position_for(self, pill: QRect, orientation: Orientation) -> QPoint:
        screen = QGuiApplication.screenAt(pill.center()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        gap = 8
        if orientation == "vertical":
            # Docked on a side: open towards the middle of the screen.
            if pill.center().x() < geo.center().x():
                x = pill.right() + gap
            else:
                x = pill.left() - gap - self.width()
            y = pill.center().y() - self.height() // 2
        else:
            x = pill.center().x() - self.width() // 2
            y = pill.top() - gap - self.height()
            if y < geo.top():
                y = pill.bottom() + gap
        x = max(geo.left() + 4, min(x, geo.right() - self.width() - 4))
        y = max(geo.top() + 4, min(y, geo.bottom() - self.height() - 4))
        return QPoint(x, y)

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        painter.fillPath(path, QColor(0, 0, 0, 245))
        painter.setPen(QPen(QColor("#2A2A2A"), 1.0))
        painter.drawPath(path)
        if self._show_dot:
            painter.setPen(QPen(self._accent, 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            center = QPointF(16.0, min(self.height() / 2.0, 20.0))
            painter.drawEllipse(center, 6.0, 6.0)
            painter.drawLine(QPointF(center.x(), center.y() - 3.0), QPointF(center.x(), center.y() + 0.6))
            painter.drawPoint(QPointF(center.x(), center.y() + 3.0))


class FloatingPill(QWidget):
    """Frameless floating pill overlay that never steals window focus."""

    mic_clicked = Signal()
    settings_clicked = Signal()
    language_cycled = Signal()
    position_changed = Signal(int, int)

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._state: PillState = "idle"
        self._orientation: Orientation = "horizontal"
        # Screen side the vertical pill hugs; it grows away from that side.
        self._dock_side: Literal["left", "right"] | None = None
        self._hovered = False
        self._progress = 0.0  # 0 = idle capsule, 1 = fully open
        self._level = 0.0
        self._phase = 0.0
        self._bars = [0.0] * DOT_COUNT
        self._press_pos: QPoint | None = None
        self._drag_offset: QPoint | None = None
        self._dragging = False

        self._hotkey_hint = "Ctrl + Space"
        self._lang_mode: LanguageMode = "auto"

        self.card = MessageCard()

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(16)
        self._tick_timer.timeout.connect(self._tick)

        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._reset_to_idle)

        self._hover_hint_timer = QTimer(self)
        self._hover_hint_timer.setSingleShot(True)
        self._hover_hint_timer.timeout.connect(self._show_hover_hint)

        self._apply_window_size()

    # ----- geometry -------------------------------------------------------

    def _window_size(self) -> tuple[int, int]:
        long_side = int(OPEN_LONG) + 2 * WINDOW_MARGIN
        short_side = int(OPEN_SHORT) + 2 * WINDOW_MARGIN
        if self._orientation == "vertical":
            return short_side, long_side
        return long_side, short_side

    def _apply_window_size(self) -> None:
        w, h = self._window_size()
        self.setFixedSize(w, h)

    def _set_orientation(self, orientation: Orientation) -> None:
        if orientation == self._orientation:
            return
        center = self.geometry().center()
        self._orientation = orientation
        self._apply_window_size()
        self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
        self.update()

    def _capsule_rect(self) -> QRectF:
        t = self._progress
        long_len = _lerp(IDLE_LONG, OPEN_LONG, t)
        short_len = _lerp(IDLE_SHORT, OPEN_SHORT, t)
        w, h = (short_len, long_len) if self._orientation == "vertical" else (long_len, short_len)
        y = (self.height() - h) / 2.0
        if self._dock_side == "left":
            x = float(WINDOW_MARGIN)
        elif self._dock_side == "right":
            x = self.width() - WINDOW_MARGIN - w
        else:
            x = (self.width() - w) / 2.0
        return QRectF(x, y, w, h)

    def _screen_geometry(self) -> QRect:
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        return screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)

    def _dock_to_nearest_edge(self) -> None:
        """Go vertical and hug the side when dropped near a screen side."""
        geo = self._screen_geometry()
        center = self.geometry().center()
        if center.x() - geo.left() < EDGE_DOCK_DISTANCE:
            self._set_orientation("vertical")
            self._dock_side = "left"
            self.move(geo.left() + EDGE_GAP - WINDOW_MARGIN, self.y())
        elif geo.right() - center.x() < EDGE_DOCK_DISTANCE:
            self._set_orientation("vertical")
            self._dock_side = "right"
            self.move(geo.right() + 1 - self.width() - EDGE_GAP + WINDOW_MARGIN, self.y())
        else:
            self._set_orientation("horizontal")
            self._dock_side = None
        # Keep the whole window on screen.
        x = max(geo.left() - WINDOW_MARGIN, min(self.x(), geo.right() - self.width() + WINDOW_MARGIN))
        y = max(geo.top(), min(self.y(), geo.bottom() - self.height()))
        self.move(x, y)

    def place_default(self, saved_pos: list[int] | None = None) -> None:
        if saved_pos and len(saved_pos) == 2:
            self.move(saved_pos[0], saved_pos[1])
        else:
            geo = self._screen_geometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + geo.height() - self.height() - 14
            self.move(x, y)
        self._dock_to_nearest_edge()

    # ----- public API used by the controller ------------------------------

    def update_meta(self, hotkey: str, lang_mode: LanguageMode) -> None:
        self._hotkey_hint = hotkey.replace("+", " + ").title().replace("Right_Alt", "Right Alt")
        self._lang_mode = lang_mode
        if self.card.isVisible() and self._hovered and self._state == "idle":
            self._show_hover_hint()

    def set_audio_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, level))

    def show_info(self, text: str, duration_ms: int = 2500) -> None:
        """Short grey note next to the pill (used for command mode)."""
        self.card.show_message(text, "info", self.geometry(), self._orientation, duration_ms=duration_ms)

    def set_state(self, state: PillState, message: str = "") -> None:
        self._reset_timer.stop()
        self._state = state
        if state in ("recording", "processing"):
            self._hover_hint_timer.stop()
            self.card.hide()
        elif state == "done":
            self.card.hide()
            self._reset_timer.start(700)
        elif state == "error":
            self.card.show_message(
                message or "Something went wrong",
                "error",
                self.geometry(),
                self._orientation,
                duration_ms=4500,
            )
            self._reset_timer.start(4500)
        elif state == "idle":
            self._level = 0.0
        self._start_ticking()

    # ----- animation ------------------------------------------------------

    def _target_progress(self) -> float:
        return 1.0 if (self._state != "idle" or self._hovered) else 0.0

    def _start_ticking(self) -> None:
        if not self._tick_timer.isActive():
            self._tick_timer.start()

    def _tick(self) -> None:
        target = self._target_progress()
        # Quick ease towards the target: opens/closes in roughly 120 ms.
        self._progress += (target - self._progress) * 0.32
        if abs(target - self._progress) < 0.004:
            self._progress = target

        self._phase += 0.22
        n = DOT_COUNT
        for i in range(n):
            centre_weight = 1.0 - abs(i - (n - 1) / 2.0) / (n / 1.6)
            if self._state == "recording":
                wave = 0.5 + 0.5 * math.sin(self._phase * 1.3 + i * 0.9)
                goal = self._level * (0.45 + 0.55 * wave) * max(0.3, centre_weight)
            else:
                goal = 0.0
            self._bars[i] = self._bars[i] * 0.6 + min(1.0, goal) * 0.4

        self.update()
        animating = self._state in ("recording", "processing")
        settled = self._progress == target and max(self._bars) < 0.01
        if settled and not animating:
            self._tick_timer.stop()

    def _reset_to_idle(self) -> None:
        self.set_state("idle")

    # ----- painting -------------------------------------------------------

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._progress
        rect = self._capsule_rect()
        radius = min(rect.width(), rect.height()) / 2.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        fill = QColor(0, 0, 0, int(_lerp(215, 250, t)))
        painter.fillPath(path, fill)
        border = QColor(
            int(_lerp(0x7A, 0x2A, t)), int(_lerp(0x7A, 0x2A, t)), int(_lerp(0x7A, 0x2A, t))
        )
        painter.setPen(QPen(border, 1.0))
        painter.drawPath(path)

        if t < 0.35:
            return
        self._paint_dots(painter, rect, min(1.0, (t - 0.35) / 0.65))

    def _paint_dots(self, painter: QPainter, rect: QRectF, opacity: float) -> None:
        vertical = self._orientation == "vertical"
        centre = rect.center()
        short_len = rect.width() if vertical else rect.height()
        span = (DOT_COUNT - 1) * DOT_SPACING
        max_bar = short_len * 0.55

        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(DOT_COUNT):
            offset = -span / 2.0 + i * DOT_SPACING
            if self._state == "processing":
                # A soft highlight sweeps along the dots while transcribing.
                pos = (self._phase * 0.45) % (DOT_COUNT + 4) - 2
                glow = max(0.0, 1.0 - abs(i - pos) / 2.2)
                shade = int(_lerp(0x6B, 0xF5, glow))
            elif self._state == "error":
                shade = -1
            elif self._state == "recording":
                shade = int(_lerp(0x9A, 0xF5, min(1.0, self._bars[i] * 2.0)))
            else:
                shade = 0x8A
            color = QColor("#F87171") if shade < 0 else QColor(shade, shade, shade)
            if self._state == "done":
                color = QColor("#2DD4BF")
            color.setAlphaF(opacity)
            painter.setBrush(color)

            across = DOT_SIZE + self._bars[i] * max_bar
            if vertical:
                r = QRectF(centre.x() - across / 2.0, centre.y() + offset - DOT_SIZE / 2.0, across, DOT_SIZE)
            else:
                r = QRectF(centre.x() + offset - DOT_SIZE / 2.0, centre.y() - across / 2.0, DOT_SIZE, across)
            painter.drawRoundedRect(r, 0.6, 0.6)

    # ----- hover / mouse --------------------------------------------------

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self._start_ticking()
        if self._state == "idle":
            self._hover_hint_timer.start(350)

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self._hover_hint_timer.stop()
        if self._state == "idle":
            self.card.hide()
        self._start_ticking()

    def _show_hover_hint(self) -> None:
        if not self._hovered or self._state != "idle":
            return
        lang = LANG_LABELS.get(self._lang_mode, "Auto")
        self.card.show_message(
            f"Click or hold {self._hotkey_hint} to dictate  ·  {lang}\nRight-click for options",
            "info",
            self.geometry(),
            self._orientation,
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._drag_offset = self._press_pos - self.frameGeometry().topLeft()
            self._dragging = False
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_menu()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press_pos is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        pos = event.globalPosition().toPoint()
        if not self._dragging and (pos - self._press_pos).manhattanLength() >= DRAG_THRESHOLD:
            self._dragging = True
            self.card.hide()
            # Free-floating while dragged; docking is decided on release.
            self._set_orientation("horizontal")
            self._dock_side = None
            self._drag_offset = QPoint(self.width() // 2, self.height() // 2)
        if self._dragging and self._drag_offset is not None:
            self.move(pos - self._drag_offset)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press_pos is None:
            return
        if self._dragging:
            self._dock_to_nearest_edge()
            pos = self.pos()
            self.position_changed.emit(pos.x(), pos.y())
        else:
            self.card.hide()
            self.mic_clicked.emit()
        self._press_pos = None
        self._drag_offset = None
        self._dragging = False
        event.accept()

    def _show_menu(self) -> None:
        self._hover_hint_timer.stop()
        self.card.hide()
        menu = QMenu()
        menu.setStyleSheet(
            "QMenu { background: #0A0A0A; color: #E5E5E5; border: 1px solid #2A2A2A; padding: 4px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 6px; }"
            "QMenu::item:selected { background: #1F1F1F; }"
        )
        dictate = QAction("Stop dictation" if self._state == "recording" else "Start dictation", menu)
        dictate.triggered.connect(self.mic_clicked.emit)
        lang = QAction(f"Language: {LANG_LABELS.get(self._lang_mode, 'Auto')}  (switch)", menu)
        lang.triggered.connect(self.language_cycled.emit)
        settings = QAction("Settings & history", menu)
        settings.triggered.connect(self.settings_clicked.emit)
        hide = QAction("Hide pill (show again from tray)", menu)
        hide.triggered.connect(self.hide)
        for action in (dictate, lang, settings):
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(hide)
        menu.exec(QCursor.pos())

    def hideEvent(self, event: object) -> None:
        self.card.hide()
        super().hideEvent(event)
