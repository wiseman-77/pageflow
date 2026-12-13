"""PageFlow dashboard: home, history, language & style, and settings.

A dark, minimal window with a sidebar. Settings save automatically; pages fade
in, stats count up, and list rows reveal their actions on hover.
"""

from __future__ import annotations

import ctypes
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pyperclip
from PySide6.QtCore import (
    QPointF,
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QFileDialog,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .audio import list_input_devices
from . import __version__, autostart, offline, updater
from .learning import learned_terms, merge_vocabulary
from . import filetranscribe
from .config import (
    ASK_HOTKEY_PRESETS,
    COMMAND_HOTKEY_PRESETS,
    GEMINI_MODELS,
    HOTKEY_PRESETS,
    OPENROUTER_MODELS,
    AppConfig,
    HistoryEntry,
    HistoryStore,
    LanguageMode,
    ProviderType,
)
from .transcriber import fetch_available_models, test_api_connection
from .ui_icons import (
    ASK_SVG,
    BRAND_BLUE,
    CHECK_SVG,
    COMMAND_SVG,
    COPY_SVG,
    EYE_SVG,
    FILE_AUDIO_SVG,
    GEAR_SVG,
    HISTORY_SVG,
    HOME_SVG,
    app_icon,
    logo_pixmap,
    MOON_SVG,
    SEARCH_SVG,
    STYLE_SVG,
    SUN_SVG,
    TRASH_SVG,
    svg_to_icon,
    svg_to_pixmap,
)

# ----- design tokens --------------------------------------------------------

# Soft graphite dark (not near-black) and a warm paper light. apply_theme()
# swaps these module-level names; widgets read them when built or painted.
PALETTES: dict[str, dict[str, object]] = {
    "dark": {
        "BG": "#1C1C1E", "PANEL": "#232326", "CARD": "#2A2A2E", "CARD_HOVER": "#323237",
        "LINE": "#37373C", "TEXT": "#EDEDEF", "MUTED": "#9D9DA4", "FAINT": "#73737B",
        "GLASS": "rgba(44, 44, 49, 0.78)", "GLASS_HOVER": "rgba(54, 54, 60, 0.88)",
        "INPUT": "#1F1F22", "SUBTLE": "#3B3B41", "FOCUS": "#5B5B63", "SCROLL": "#3E3E44",
        "TRACK_OFF": "#3E3E44", "KNOB_ON": "#1C1C1E", "KNOB_OFF": "#D4D4D8",
        "BAR_OFF": "#34343A", "BAR_ON": "#5A5A62",
        "PRIMARY": "#EDEDEF", "PRIMARY_TEXT": "#161618", "PRIMARY_HOVER": "#FFFFFF",
        "GOOD": "#4ADE80", "DANGER": "#F87171",
        # Slow-moving glow colours for the panel background (r, g, b, alpha).
        "BLOBS": [(82, 145, 253, 40), (139, 92, 246, 30), (45, 212, 191, 22)],
    },
    "light": {
        "BG": "#ECECE9", "PANEL": "#F7F7F5", "CARD": "#FFFFFF", "CARD_HOVER": "#F4F4F1",
        "LINE": "#E2E2DE", "TEXT": "#18181B", "MUTED": "#66666E", "FAINT": "#9A9AA1",
        "GLASS": "rgba(255, 255, 255, 0.74)", "GLASS_HOVER": "rgba(255, 255, 255, 0.92)",
        "INPUT": "#FAFAF8", "SUBTLE": "#ECECE8", "FOCUS": "#B8B8B1", "SCROLL": "#D2D2CC",
        "TRACK_OFF": "#DADAD4", "KNOB_ON": "#FFFFFF", "KNOB_OFF": "#FFFFFF",
        "BAR_OFF": "#E8E8E4", "BAR_ON": "#C6C6BF",
        "PRIMARY": "#18181B", "PRIMARY_TEXT": "#FFFFFF", "PRIMARY_HOVER": "#000000",
        "GOOD": "#16A34A", "DANGER": "#DC2626",
        "BLOBS": [(82, 145, 253, 52), (139, 92, 246, 34), (45, 212, 191, 40)],
    },
}
ACCENT = BRAND_BLUE  # logo blue, used sparingly (keycaps, today's bar)
ACCENT_TEXT = "#FFFFFF"

BG = PANEL = CARD = CARD_HOVER = LINE = TEXT = MUTED = FAINT = ""
GLASS = GLASS_HOVER = INPUT = SUBTLE = FOCUS = SCROLL = TRACK_OFF = KNOB_ON = KNOB_OFF = ""
BAR_OFF = BAR_ON = PRIMARY = PRIMARY_TEXT = PRIMARY_HOVER = GOOD = DANGER = ""
BLOBS: list[tuple[int, int, int, int]] = []
IS_DARK = True


def resolve_theme(choice: str) -> str:
    """Map 'system' / 'light' / 'dark' to the palette to use."""
    if choice in ("light", "dark"):
        return choice
    try:
        from PySide6.QtGui import QGuiApplication

        scheme = QGuiApplication.styleHints().colorScheme()
        return "light" if scheme == Qt.ColorScheme.Light else "dark"
    except Exception:
        return "dark"


def apply_theme(choice: str) -> str:
    """Load a palette into the module tokens. Returns 'light' or 'dark'."""
    global IS_DARK
    name = resolve_theme(choice)
    globals().update(PALETTES[name])
    IS_DARK = name == "dark"
    return name


apply_theme("dark")

UI_FONT = "'Segoe UI Variable Text', 'Segoe UI', sans-serif"
SERIF = "Georgia"

LANGUAGES: list[tuple[LanguageMode, str, str, str]] = [
    ("auto", "Auto", "Detects English, Hindi or Hinglish", "Matches how you speak"),
    ("english", "English", "Always writes English", "Let's meet tomorrow at ten."),
    ("hindi", "Hindi", "Devanagari script", "कल दस बजे मिलते हैं।"),
    ("hinglish", "Hinglish", "Hindi in Roman letters", "Kal das baje milte hain."),
]
LANG_SHORT: dict[str, str] = {"auto": "Auto", "english": "EN", "hindi": "HI", "hinglish": "HING"}

CHEVRON_DOWN_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>"""


def _chevron_image(color: str) -> str:
    """Render the combo box arrow to a PNG (style sheets need a file) and
    return its path with forward slashes."""
    import tempfile
    from pathlib import Path

    folder = Path(tempfile.gettempdir()) / "PageFlow-ui"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"chevron-{color.lstrip('#').lower()}.png"
    if not path.exists():
        svg_to_pixmap(CHEVRON_DOWN_SVG, size=32, color=color).save(str(path), "PNG")
    return path.as_posix()


def build_qss() -> str:
    chevron = _chevron_image(MUTED)
    return f"""
QMainWindow, QWidget#Root {{ background: {BG}; }}
QWidget {{ color: {TEXT}; font-family: {UI_FONT}; font-size: 13px; }}
QFrame.Card {{ background: {GLASS}; border: 1px solid {LINE}; border-radius: 14px; }}
QLabel {{ background: transparent; }}
QLabel.Muted {{ color: {MUTED}; }}
QLabel.Faint {{ color: {FAINT}; font-size: 12px; }}
QLabel.Eyebrow {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1.4px; }}
QLabel.PageTitle {{ font-size: 26px; font-weight: 600; letter-spacing: -0.4px; }}
QLabel.CardTitle {{ font-size: 15px; font-weight: 600; }}
QLineEdit, QComboBox {{
    background: {INPUT}; border: 1px solid {LINE}; border-radius: 9px;
    padding: 8px 11px; min-height: 18px; selection-background-color: {SUBTLE};
}}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {FOCUS}; }}
QPlainTextEdit {{
    background: {INPUT}; border: 1px solid {FOCUS}; border-radius: 9px;
    padding: 6px 8px; font-size: 14px; selection-background-color: {SUBTLE};
}}
QComboBox {{ padding-right: 32px; }}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right;
    width: 30px; border: none; background: transparent;
}}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 14px; height: 14px; }}
QComboBox::down-arrow:on {{ top: 1px; }}
QComboBox QLineEdit {{ padding: 0; border: none; background: transparent; }}
QComboBox QAbstractItemView {{
    background: {CARD}; border: 1px solid {LINE}; outline: none;
    selection-background-color: {SUBTLE}; padding: 4px;
}}
QPushButton {{ border: none; }}
QPushButton.Primary {{
    background: {PRIMARY}; color: {PRIMARY_TEXT}; border-radius: 10px;
    padding: 9px 18px; font-weight: 600;
}}
QPushButton.Primary:hover {{ background: {PRIMARY_HOVER}; }}
QPushButton.Ghost {{
    background: transparent; color: {TEXT}; border: 1px solid {LINE};
    border-radius: 10px; padding: 8px 14px; font-weight: 500;
}}
QPushButton.Ghost:hover {{ background: {CARD_HOVER}; border-color: {FOCUS}; }}
QPushButton.Ghost:disabled {{ color: {FAINT}; }}
QPushButton.Icon {{ background: transparent; border-radius: 8px; padding: 6px; }}
QPushButton.Icon:hover {{ background: {SUBTLE}; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px; }}
QScrollBar::handle:vertical {{ background: {SCROLL}; border-radius: 3px; min-height: 40px; }}
QScrollBar::handle:vertical:hover {{ background: {FOCUS}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; height: 0;
}}
"""


def _cls(widget: QWidget, name: str) -> QWidget:
    widget.setProperty("class", name)
    return widget


def _label(text: str, cls: str | None = None, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    if cls:
        _cls(lbl, cls)
    lbl.setWordWrap(wrap)
    return lbl


def _hotkey_parts(hotkey: str) -> list[str]:
    names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "space": "Space", "right_alt": "Right Alt", "win": "Win"}
    return [names.get(p, p.upper()) for p in hotkey.split("+") if p]


def _set_title_bar_theme(widget: QWidget, dark: bool) -> None:
    """Ask Windows to draw this window's title bar dark or light (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        value = ctypes.c_int(1 if dark else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE is 20 on current Windows builds.
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


# ----- stats ----------------------------------------------------------------


@dataclass
class DictationStats:
    total_words: int
    wpm: int
    streak_days: int
    today_count: int
    week_words: list[int]  # oldest first, last item is today
    week_labels: list[str]


def _entry_date(entry: HistoryEntry) -> date | None:
    try:
        return datetime.fromisoformat(entry.timestamp).date()
    except ValueError:
        return None


def compute_stats(entries: Sequence[HistoryEntry], today: date | None = None) -> DictationStats:
    today = today or date.today()
    total_words = 0
    total_seconds = 0.0
    per_day: dict[date, int] = {}
    today_count = 0
    for entry in entries:
        words = len(entry.text.split())
        total_words += words
        total_seconds += max(0.0, entry.duration_sec)
        day = _entry_date(entry)
        if day is None:
            continue
        per_day[day] = per_day.get(day, 0) + words
        if day == today:
            today_count += 1

    wpm = int(round(total_words / (total_seconds / 60.0))) if total_seconds > 0 else 0

    # Streak: consecutive days with dictations, ending today (or yesterday,
    # so the streak is not shown as broken before you have dictated today).
    cursor = today if today in per_day else today - timedelta(days=1)
    streak = 0
    while cursor in per_day:
        streak += 1
        cursor -= timedelta(days=1)

    days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    return DictationStats(
        total_words=total_words,
        wpm=wpm,
        streak_days=streak,
        today_count=today_count,
        week_words=[per_day.get(d, 0) for d in days],
        week_labels=[d.strftime("%a")[0] for d in days],
    )


# ----- small animated widgets -----------------------------------------------


class ToggleSwitch(QAbstractButton):
    """iOS-style switch with an animated knob."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(40, 23)
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)

    def _on_anim(self, value: float) -> None:
        self._pos = float(value)
        self.update()

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - Qt naming
        super().setChecked(checked)
        self._anim.stop()
        self._pos = 1.0 if checked else 0.0
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(40, 23)

    def paintEvent(self, event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        off, on = QColor(TRACK_OFF), QColor(TEXT)
        track = QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos),
        )
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = self.height() - 6
        x = 3 + (self.width() - 6 - d) * self._pos
        p.setBrush(QColor(KNOB_ON) if self._pos > 0.5 else QColor(KNOB_OFF))
        if not IS_DARK:
            p.setPen(QPen(QColor(0, 0, 0, 28), 1))
        p.drawEllipse(QRectF(x, 3, d, d))


class Segmented(QWidget):
    """Segmented control with a sliding selection pill."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._options = options
        self._index = 0
        self._x = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        self._font = f
        fm = QFontMetrics(f)
        self._seg_w = max(fm.horizontalAdvance(label) for _, label in options) + 28
        self.setFixedSize(int(self._seg_w * len(options) + 8), 34)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def value(self) -> str:
        return self._options[self._index][0]

    def set_value(self, value: str, animate: bool = False) -> None:
        for i, (v, _) in enumerate(self._options):
            if v == value:
                self._move_to(i, animate)
                return

    def _move_to(self, index: int, animate: bool) -> None:
        self._index = index
        target = 4 + index * self._seg_w
        self._anim.stop()
        if animate:
            self._anim.setStartValue(self._x)
            self._anim.setEndValue(float(target))
            self._anim.start()
        else:
            self._x = float(target)
        self.update()

    def _on_anim(self, value: float) -> None:
        self._x = float(value)
        self.update()

    def mousePressEvent(self, event: object) -> None:
        x = event.position().x()  # type: ignore[attr-defined]
        index = int(max(0, min(len(self._options) - 1, (x - 4) // self._seg_w)))
        if index != self._index:
            self._move_to(index, True)
            self.changed.emit(self.value())

    def paintEvent(self, event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(LINE), 1))
        p.setBrush(QColor(INPUT))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 10, 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(SUBTLE if IS_DARK else CARD))
        if not IS_DARK:
            p.setPen(QPen(QColor(LINE), 1))
        p.drawRoundedRect(QRectF(self._x, 4, self._seg_w, self.height() - 8), 7, 7)
        p.setFont(self._font)
        for i, (_, label) in enumerate(self._options):
            centre = 4 + i * self._seg_w + self._seg_w / 2
            dist = abs((self._x + self._seg_w / 2) - centre) / self._seg_w
            p.setPen(QColor(TEXT) if dist < 0.5 else QColor(MUTED))
            rect = QRectF(4 + i * self._seg_w, 0, self._seg_w, self.height())
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)


class CountUpLabel(QLabel):
    """Serif number that counts up to its value."""

    def __init__(self, size: int = 34, parent: QWidget | None = None) -> None:
        super().__init__("0", parent)
        self.setStyleSheet(f"font-family: {SERIF}; font-size: {size}px; color: {TEXT};")
        self._value = 0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(900)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda v: self.setText(f"{int(v):,}"))

    def set_value(self, value: int, animate: bool = True) -> None:
        self._anim.stop()
        if not animate or value == self._value:
            self._value = value
            self.setText(f"{value:,}")
            return
        self._anim.setStartValue(self._value if animate else 0)
        self._anim.setEndValue(value)
        self._value = value
        self._anim.start()

    def replay(self) -> None:
        """Count up again from zero (used when the page comes into view)."""
        if self._value <= 0:
            return
        self._anim.stop()
        self._anim.setStartValue(0)
        self._anim.setEndValue(self._value)
        self._anim.start()


class WeekBars(QWidget):
    """Seven rounded bars for words per day; grows in when shown."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(96)
        self._values = [0] * 7
        self._labels = [""] * 7
        self._grow = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(700)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, value: float) -> None:
        self._grow = float(value)
        self.update()

    def set_data(self, values: list[int], labels: list[str]) -> None:
        self._values = values
        self._labels = labels
        self.update()

    def replay(self) -> None:
        self._anim.stop()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def paintEvent(self, event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self._values)
        label_h = 18
        chart_h = self.height() - label_h - 4
        peak = max(self._values) or 1
        slot = self.width() / n
        bar_w = min(18.0, slot * 0.46)
        f = QFont(self.font())
        f.setPixelSize(11)
        p.setFont(f)
        for i, value in enumerate(self._values):
            x = i * slot + (slot - bar_w) / 2
            frac = (value / peak) * self._grow
            h = max(4.0, frac * chart_h)
            is_today = i == n - 1
            color = QColor(ACCENT) if is_today and value else QColor(BAR_ON if value else BAR_OFF)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(x, chart_h - h, bar_w, h), bar_w / 2.6, bar_w / 2.6)
            p.setPen(QColor(TEXT if is_today else FAINT))
            p.drawText(QRectF(i * slot, chart_h + 4, slot, label_h), Qt.AlignmentFlag.AlignCenter, self._labels[i])


class Toast(QLabel):
    """Small pill message that fades in and out at the bottom of the panel."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            f"background: {PRIMARY}; color: {PRIMARY_TEXT}; border-radius: 15px; padding: 6px 14px;"
            "font-size: 12px; font-weight: 600;"
        )
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(200)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self.hide()

    def show_text(self, text: str) -> None:
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None:
            self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 22)
        self.show()
        self.raise_()
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._hide_timer.start(1400)

    def _fade_out(self) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.start()


def fade_in(widget: QWidget, duration: int = 260, delay: int = 0) -> None:
    """Fade a widget in, then drop the effect so it renders normally."""
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _done() -> None:
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_done)
    if delay:
        QTimer.singleShot(delay, anim.start)
    else:
        anim.start()


class SmoothScrollArea(QScrollArea):
    """Scroll area that glides to the target on mouse-wheel steps.

    Each wheel notch moves the target; an eased animation carries the
    scrollbar there, and quick notches stack onto the moving target.
    Touchpads already send fine pixel deltas, so those pass straight through.
    """

    STEP_PX = 120  # pixels per wheel notch
    DURATION_MS = 320

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._target: int | None = None
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(self.DURATION_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda v: self.verticalScrollBar().setValue(int(v)))
        self._anim.finished.connect(self._clear_target)

    def _clear_target(self) -> None:
        self._target = None

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not event.pixelDelta().isNull() or event.modifiers() != Qt.KeyboardModifier.NoModifier:
            self._anim.stop()
            self._target = None
            super().wheelEvent(event)
            return
        notches = event.angleDelta().y() / 120.0
        if notches == 0:
            super().wheelEvent(event)
            return
        bar = self.verticalScrollBar()
        start = self._target if self._target is not None else bar.value()
        target = int(round(start - notches * self.STEP_PX))
        target = max(bar.minimum(), min(bar.maximum(), target))
        event.accept()
        if target == bar.value() and self._target is None:
            return
        self._target = target
        self._anim.stop()
        self._anim.setStartValue(bar.value())
        self._anim.setEndValue(target)
        self._anim.start()


# ----- sidebar ----------------------------------------------------------------


class NavButton(QPushButton):
    def __init__(self, text: str, svg: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._svg = svg
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(38)
        self.setIconSize(QSize(17, 17))
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def _restyle(self, checked: bool) -> None:
        color = TEXT if checked else MUTED
        self.setIcon(svg_to_icon(self._svg, size=34, color=color))
        self.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {color}; text-align: left;"
            f" padding-left: 12px; font-size: 13px; font-weight: {600 if checked else 500};"
            " border-radius: 10px; }"
            f"QPushButton:hover {{ color: {TEXT}; }}"
        )


class Sidebar(QWidget):
    page_selected = Signal(int)
    theme_toggle_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(224)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 22, 12, 18)
        lay.setSpacing(4)

        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 0)
        brand.setSpacing(8)
        mark = QLabel()
        mark.setPixmap(logo_pixmap(26))
        brand.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        # Two-tone wordmark, as in the logo: "Page" in the text colour, "Flow" in blue.
        name = QLabel(f"Page<span style='color:{BRAND_BLUE};'>Flow</span>")
        name.setTextFormat(Qt.TextFormat.RichText)
        name.setStyleSheet("font-size: 18px; font-weight: 650; letter-spacing: -0.3px;")
        brand.addWidget(name)
        brand.addStretch()
        theme_btn = QPushButton()
        _cls(theme_btn, "Icon")
        theme_btn.setIcon(svg_to_icon(SUN_SVG if IS_DARK else MOON_SVG, size=32, color=MUTED))
        theme_btn.setIconSize(QSize(16, 16))
        theme_btn.setToolTip("Switch to light mode" if IS_DARK else "Switch to dark mode")
        theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        theme_btn.clicked.connect(self.theme_toggle_requested.emit)
        brand.addWidget(theme_btn)
        lay.addLayout(brand)
        lay.addSpacing(26)

        # The highlight sits behind the buttons and slides between them.
        self._highlight = QFrame(self)
        self._highlight.setStyleSheet(f"background: {CARD}; border: 1px solid {LINE}; border-radius: 10px;")
        self._highlight.lower()
        self._hl_anim = QPropertyAnimation(self._highlight, b"geometry", self)
        self._hl_anim.setDuration(260)
        self._hl_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.buttons: list[NavButton] = []
        for i, (text, svg) in enumerate(
            [
                ("Home", HOME_SVG),
                ("Language && style", STYLE_SVG),
                ("Commands", COMMAND_SVG),
                ("Ask && Control", ASK_SVG),
                ("Transcribe", FILE_AUDIO_SVG),
                ("History", HISTORY_SVG),
                ("Settings", GEAR_SVG),
            ]
        ):
            btn = NavButton(text, svg, self)
            btn.clicked.connect(lambda _=False, idx=i: self.select(idx))
            lay.addWidget(btn)
            self.buttons.append(btn)

        lay.addStretch()

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet(
            f"background: {CARD}; border: 1px solid {LINE}; border-radius: 12px;"
            f" padding: 11px 12px; color: {MUTED}; font-size: 12px;"
        )
        lay.addWidget(self.status)
        self._current = 0
        self.buttons[0].setChecked(True)

    def set_status(self, hotkey: str, language: str, provider_ready: bool) -> None:
        keys = " + ".join(_hotkey_parts(hotkey))
        dot = GOOD if provider_ready else DANGER
        state = "Ready" if provider_ready else "Add an API key in Settings"
        self.status.setText(
            f"<span style='color:{dot}'>●</span>&nbsp; <span style='color:{TEXT}'>{state}</span>"
            f"<br><span style='color:{FAINT}'>{keys}  ·  {language}</span>"
        )

    def select(self, index: int, animate: bool = True) -> None:
        self._current = index
        for i, btn in enumerate(self.buttons):
            btn.setChecked(i == index)
        self._move_highlight(animate)
        self.page_selected.emit(index)

    def _move_highlight(self, animate: bool) -> None:
        target = self.buttons[self._current].geometry()
        if not animate or not self._highlight.isVisible() or self._highlight.width() == 0:
            self._highlight.setGeometry(target)
            self._highlight.show()
            return
        self._hl_anim.stop()
        self._hl_anim.setStartValue(self._highlight.geometry())
        self._hl_anim.setEndValue(target)
        self._hl_anim.start()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        QTimer.singleShot(0, lambda: self._move_highlight(False))

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        QTimer.singleShot(0, lambda: self._move_highlight(False))


# ----- dictation rows ---------------------------------------------------------


class DictationRow(QWidget):
    """One dictation: time, text, and edit/copy/delete actions shown on hover."""

    copy_requested = Signal(object)
    delete_requested = Signal(object)
    edit_saved = Signal(object, str)

    def __init__(self, entry: HistoryEntry, show_date: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self._hover = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 14, 12, 14)
        lay.setSpacing(18)

        try:
            ts = datetime.fromisoformat(entry.timestamp)
            when = ts.strftime("%d %b, %I:%M %p" if show_date else "%I:%M %p").lstrip("0").lower()
            when = when.replace(" am", " am").replace(" pm", " pm")
        except ValueError:
            when = entry.timestamp
        time_lbl = _label(when, "Faint")
        time_lbl.setFixedWidth(104 if show_date else 64)
        time_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        time_lbl.setContentsMargins(0, 2, 0, 0)
        lay.addWidget(time_lbl, 0, Qt.AlignmentFlag.AlignTop)

        body = QVBoxLayout()
        body.setSpacing(5)
        text = QLabel(entry.text)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text.setStyleSheet(f"color: {TEXT}; font-size: 14px; line-height: 140%;")
        body.addWidget(text)
        self.text_lbl = text
        self._body = body
        self._editor: QWidget | None = None
        words = len(entry.text.split())
        meta = _label(f"{LANG_SHORT.get(entry.language_mode, entry.language_mode)}  ·  {words} words  ·  {entry.duration_sec:.1f}s", "Faint")
        meta.setStyleSheet(f"color: {FAINT}; font-size: 11px;")
        body.addWidget(meta)
        lay.addLayout(body, 1)

        self.actions = QWidget()
        act = QHBoxLayout(self.actions)
        act.setContentsMargins(0, 0, 0, 0)
        act.setSpacing(2)
        self.edit_btn = self._icon_button(COMMAND_SVG, "Fix mistakes (new names are learned)")
        self.edit_btn.clicked.connect(self._start_edit)
        act.addWidget(self.edit_btn)
        self.copy_btn = self._icon_button(COPY_SVG, "Copy")
        self.copy_btn.clicked.connect(self._on_copy)
        self.delete_btn = self._icon_button(TRASH_SVG, "Delete")
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.entry))
        act.addWidget(self.copy_btn)
        act.addWidget(self.delete_btn)
        self._actions_fx = QGraphicsOpacityEffect(self.actions)
        self._actions_fx.setOpacity(0.0)
        self.actions.setGraphicsEffect(self._actions_fx)
        lay.addWidget(self.actions, 0, Qt.AlignmentFlag.AlignTop)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.valueChanged.connect(self._on_hover_anim)

    def _icon_button(self, svg: str, tip: str) -> QPushButton:
        btn = QPushButton()
        _cls(btn, "Icon")
        btn.setIcon(svg_to_icon(svg, size=32, color=MUTED))
        btn.setIconSize(QSize(16, 16))
        btn.setToolTip(tip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _start_edit(self) -> None:
        if self._editor is not None:
            return
        editor = QWidget()
        v = QVBoxLayout(editor)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        box = QPlainTextEdit(self.entry.text)
        box.setFixedHeight(min(200, max(72, box.fontMetrics().lineSpacing() * (len(self.entry.text) // 70 + 3))))
        v.addWidget(box)
        hint = _label("Names you fix here are learned.", "Faint")
        v.addWidget(hint)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        _cls(cancel, "Ghost")
        save = QPushButton("Save")
        _cls(save, "Primary")
        for b in (cancel, save):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)
        v.addLayout(row)
        cancel.clicked.connect(self._end_edit)
        save.clicked.connect(lambda: self._save_edit(box.toPlainText()))
        editor.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.text_lbl.hide()
        self._body.insertWidget(1, editor)
        self._editor = editor
        box.setFocus()
        box.moveCursor(box.textCursor().MoveOperation.End)

    def _save_edit(self, text: str) -> None:
        text = text.strip()
        self._end_edit()
        if text and text != self.entry.text:
            self.edit_saved.emit(self.entry, text)

    def _end_edit(self) -> None:
        if self._editor is not None:
            self._editor.deleteLater()
            self._editor = None
        self.text_lbl.show()

    def _on_copy(self) -> None:
        self.copy_requested.emit(self.entry)
        self.copy_btn.setIcon(svg_to_icon(CHECK_SVG, size=32, color=GOOD))
        QTimer.singleShot(1200, lambda: self.copy_btn.setIcon(svg_to_icon(COPY_SVG, size=32, color=MUTED)))

    def _on_hover_anim(self, value: float) -> None:
        self._hover = float(value)
        self._actions_fx.setOpacity(self._hover)
        self.update()

    def _animate_hover(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, event: object) -> None:
        self._animate_hover(1.0)

    def leaveEvent(self, event: object) -> None:
        self._animate_hover(0.0)

    def paintEvent(self, event: object) -> None:
        if self._hover <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(CARD_HOVER)
        c.setAlphaF(self._hover)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(4, 2, -4, -2), 10, 10)


class DictationList(QFrame):
    """Card holding dictation rows separated by hairlines."""

    copy_requested = Signal(object)
    delete_requested = Signal(object)
    edit_saved = Signal(object, str)

    def __init__(self, empty_text: str, show_date: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        _cls(self, "Card")
        self._empty_text = empty_text
        self._show_date = show_date
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(4, 6, 4, 6)
        self._lay.setSpacing(0)

    def set_entries(self, entries: Sequence[HistoryEntry], animate: bool = False) -> None:
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        if not entries:
            empty = _label(self._empty_text, "Muted", wrap=True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(24, 34, 24, 34)
            self._lay.addWidget(empty)
            return

        for i, entry in enumerate(entries):
            if i:
                line = QFrame()
                line.setFixedHeight(1)
                line.setStyleSheet(f"background: {LINE}; margin: 0 16px;")
                self._lay.addWidget(line)
            row = DictationRow(entry, show_date=self._show_date)
            row.copy_requested.connect(self.copy_requested.emit)
            row.delete_requested.connect(self.delete_requested.emit)
            row.edit_saved.connect(self.edit_saved.emit)
            self._lay.addWidget(row)
            if animate and i < 12:
                fade_in(row, duration=320, delay=40 * i)


# ----- background workers -------------------------------------------------------


class FileTranscribeWorker(QThread):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, path: str, config: AppConfig) -> None:
        super().__init__()
        self.path = path
        self.config = config

    def run(self) -> None:
        try:
            result = filetranscribe.transcribe_file(self.path, self.config, self.progress.emit)
            self.done.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class DropZone(QFrame):
    """Card that accepts a dropped audio or video file."""

    file_dropped = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._restyle(False)

    def _restyle(self, active: bool) -> None:
        border = FOCUS if active else LINE
        bg = GLASS_HOVER if active else GLASS
        self.setStyleSheet(f"DropZone {{ background: {bg}; border: 1.5px dashed {border}; border-radius: 14px; }}")

    @staticmethod
    def _file_from(event: object) -> str | None:
        mime = event.mimeData()  # type: ignore[attr-defined]
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            if url.isLocalFile() and filetranscribe.is_supported(url.toLocalFile()):
                return url.toLocalFile()
        return None

    def dragEnterEvent(self, event: object) -> None:
        if self._file_from(event):
            event.acceptProposedAction()  # type: ignore[attr-defined]
            self._restyle(True)

    def dragLeaveEvent(self, event: object) -> None:
        self._restyle(False)

    def dropEvent(self, event: object) -> None:
        self._restyle(False)
        path = self._file_from(event)
        if path:
            event.acceptProposedAction()  # type: ignore[attr-defined]
            self.file_dropped.emit(path)


class ConnectionTestWorker(QThread):
    finished_result = Signal(bool, str)

    def __init__(self, provider: ProviderType, api_key: str, model: str) -> None:
        super().__init__()
        self.provider = provider
        self.api_key = api_key
        self.model = model

    def run(self) -> None:
        ok, msg = test_api_connection(self.provider, self.api_key, self.model)
        self.finished_result.emit(ok, msg)


class ModelFetchWorker(QThread):
    finished_models = Signal(list, str)

    def __init__(self, provider: ProviderType, api_key: str) -> None:
        super().__init__()
        self.provider = provider
        self.api_key = api_key

    def run(self) -> None:
        models, msg = fetch_available_models(self.provider, self.api_key)
        self.finished_models.emit(models, msg)


class GradientPanel(QFrame):
    """Rounded content panel with soft colour glows drifting slowly behind it.

    The glow is drawn into a tiny image and scaled up (it is blurry by nature),
    animates at a low frame rate, and pauses while the window is not focused.
    """

    SCALE = 10  # glow image is 1/10 of the panel size

    def __init__(self, animated: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._t = 7.0
        self._animated = animated
        self._glow: QImage | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(100)  # 10 fps; the drift is slow enough to look smooth
        self._timer.timeout.connect(self._tick)

    def set_animated(self, animated: bool) -> None:
        self._animated = animated
        self.sync_running()

    def sync_running(self) -> None:
        """Animate only while enabled, on screen, and the window has focus."""
        win = self.window()
        running = self._animated and self.isVisible() and not win.isMinimized() and win.isActiveWindow()
        if running and not self._timer.isActive():
            self._timer.start()
        elif not running:
            self._timer.stop()
        self._render_glow()
        self.update()

    def _tick(self) -> None:
        self._t += 0.1
        self._render_glow()
        self.update()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._render_glow()

    def _render_glow(self) -> None:
        w = max(8, self.width() // self.SCALE)
        h = max(8, self.height() // self.SCALE)
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(PANEL))
        p = QPainter(img)
        radius = max(w, h) * 0.62
        # Each glow follows its own slow loop (periods of roughly 40-90 s).
        paths = [(0.11, 0.0, 0.08, 1.3), (0.09, 2.1, 0.12, 0.4), (0.07, 4.2, 0.10, 2.6)]
        for (r, g, b, a), (sx, px, sy, py) in zip(BLOBS, paths):
            cx = w * (0.5 + 0.42 * math.sin(self._t * sx + px))
            cy = h * (0.5 + 0.40 * math.cos(self._t * sy + py))
            grad = QRadialGradient(QPointF(cx, cy), radius)
            grad.setColorAt(0.0, QColor(r, g, b, a))
            grad.setColorAt(0.55, QColor(r, g, b, int(a * 0.35)))
            grad.setColorAt(1.0, QColor(r, g, b, 0))
            p.fillRect(0, 0, w, h, grad)
        p.end()
        self._glow = img

    def paintEvent(self, event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)
        p.setClipPath(path)
        if self._glow is None:
            self._render_glow()
        p.drawImage(rect, self._glow)
        p.setClipping(False)
        p.setPen(QPen(QColor(LINE), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# ----- main window --------------------------------------------------------------


class LanguageCard(QFrame):
    clicked = Signal(str)

    def __init__(self, mode: str, title: str, desc: str, sample: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(118)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(4)
        t = _label(title)
        t.setStyleSheet("font-size: 15px; font-weight: 600;")
        lay.addWidget(t)
        lay.addWidget(_label(desc, "Muted"))
        lay.addStretch()
        s = _label(sample)
        s.setStyleSheet(f"font-family: {SERIF}; font-size: 15px; color: {TEXT};")
        lay.addWidget(s)
        self._restyle()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._restyle()

    def _restyle(self) -> None:
        border = TEXT if self._selected else LINE
        bg = GLASS_HOVER if self._selected else GLASS
        self.setStyleSheet(
            f"LanguageCard {{ background: {bg}; border: 1px solid {border}; border-radius: 14px; }}"
            f"LanguageCard:hover {{ border-color: {TEXT if self._selected else FOCUS}; }}"
        )

    def mousePressEvent(self, event: object) -> None:
        self.clicked.emit(self.mode)


class DashboardWindow(QMainWindow):
    """Home, history, language & style, and settings."""

    config_updated = Signal(object)
    test_dictation_requested = Signal()
    check_updates_requested = Signal()

    def __init__(self, config: AppConfig, history: HistoryStore) -> None:
        super().__init__()
        self.config = config
        self.history = history
        self._loading = True
        self._active_provider: ProviderType = config.provider
        self._test_worker: ConnectionTestWorker | None = None
        self._fetch_worker: ModelFetchWorker | None = None
        self._file_worker: FileTranscribeWorker | None = None
        self._file_result: filetranscribe.FileTranscript | None = None
        self._file_name = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._save_settings)

        self.setWindowTitle("PageFlow")
        self.setWindowIcon(app_icon())
        self.resize(1180, 780)
        self.setMinimumSize(1140, 680)

        apply_theme(self.config.theme)
        self.setStyleSheet(build_qss())
        self._build_ui()
        self._load_from_config()
        self._loading = False
        self.refresh_history(animate=False)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_system_scheme_changed)

    # ----- layout ----------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 10, 10)
        outer.setSpacing(0)

        self.sidebar = Sidebar()
        self.sidebar.page_selected.connect(self._show_page)
        self.sidebar.theme_toggle_requested.connect(self._toggle_theme)
        outer.addWidget(self.sidebar)

        self.panel = GradientPanel(self.config.animated_background)
        panel_lay = QVBoxLayout(self.panel)
        panel_lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        panel_lay.addWidget(self.stack)
        outer_wrap = QVBoxLayout()
        outer_wrap.setContentsMargins(0, 10, 0, 0)
        outer_wrap.addWidget(self.panel)
        outer.addLayout(outer_wrap, 1)

        self.stack.addWidget(self._scroll_page(self._build_home()))
        self.stack.addWidget(self._scroll_page(self._build_style()))
        self.stack.addWidget(self._scroll_page(self._build_commands()))
        self.stack.addWidget(self._scroll_page(self._build_ask()))
        self.stack.addWidget(self._scroll_page(self._build_transcribe()))
        self.stack.addWidget(self._scroll_page(self._build_history()))
        self.stack.addWidget(self._scroll_page(self._build_settings()))

        self.toast = Toast(self.panel)

    def _scroll_page(self, content: QWidget) -> QScrollArea:
        """Centre page content with a comfortable max width."""
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(48, 40, 48, 48)
        h.addStretch()
        content.setMaximumWidth(1000)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        h.addWidget(content, 100)
        h.addStretch()
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(holder)
        return scroll

    HISTORY_PAGE = 5  # sidebar and stack index of the History page

    def _show_page(self, index: int) -> None:
        if self.stack.currentIndex() == index:
            return
        self.stack.setCurrentIndex(index)
        fade_in(self.stack.currentWidget(), duration=240)
        if index == 0:
            self._replay_home_animations()
        elif index == self.HISTORY_PAGE:
            self.search_input.setFocus()

    # ----- home ------------------------------------------------------------

    def _build_home(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(28)

        # Greeting with the shortcut drawn as rounded keycaps.
        greet_row = QHBoxLayout()
        greet_row.setSpacing(8)
        self.greeting = QLabel()
        self.greeting.setStyleSheet("font-size: 25px; font-weight: 600; letter-spacing: -0.5px;")
        greet_row.addWidget(self.greeting, 0, Qt.AlignmentFlag.AlignVCenter)
        self.keycaps = QHBoxLayout()
        self.keycaps.setSpacing(7)
        greet_row.addLayout(self.keycaps)
        greet_row.setAlignment(self.keycaps, Qt.AlignmentFlag.AlignVCenter)
        greet_row.addStretch()
        lay.addLayout(greet_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        grid.setVerticalSpacing(22)
        grid.setColumnStretch(0, 1)

        # Quick start card.
        quick = QFrame()
        _cls(quick, "Card")
        q = QHBoxLayout(quick)
        q.setContentsMargins(22, 20, 20, 20)
        q.setSpacing(18)
        qtext = QVBoxLayout()
        qtext.setSpacing(4)
        qtext.addWidget(_label("Ready when you are", "CardTitle"))
        self.quick_hint = _label("", "Muted", wrap=True)
        qtext.addWidget(self.quick_hint)
        # Language switch sits under the hint so the card stays narrow.
        self.home_lang = Segmented([(m, LANG_SHORT[m]) for m, *_ in LANGUAGES])
        self.home_lang.changed.connect(self._on_language_changed)
        qtext.addSpacing(8)
        qtext.addWidget(self.home_lang, 0, Qt.AlignmentFlag.AlignLeft)
        q.addLayout(qtext, 1)
        try_btn = QPushButton("Try it now")
        _cls(try_btn, "Primary")
        try_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        try_btn.clicked.connect(self.test_dictation_requested.emit)
        q.addWidget(try_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(quick, 0, 0)

        # Stats card.
        stats = QFrame()
        _cls(stats, "Card")
        stats.setFixedWidth(300)
        s = QVBoxLayout(stats)
        s.setContentsMargins(24, 22, 24, 22)
        s.setSpacing(6)
        self.stat_words = CountUpLabel(34)
        self.stat_wpm = CountUpLabel(34)
        self.stat_streak = CountUpLabel(34)
        for number, unit in ((self.stat_words, "total words"), (self.stat_wpm, "wpm"), (self.stat_streak, "day streak")):
            row = QHBoxLayout()
            row.setSpacing(9)
            row.addWidget(number, 0, Qt.AlignmentFlag.AlignBaseline)
            u = _label(unit)
            u.setStyleSheet(f"font-size: 15px; color: {TEXT};")
            row.addWidget(u, 0, Qt.AlignmentFlag.AlignBaseline)
            row.addStretch()
            s.addLayout(row)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {LINE};")
        s.addSpacing(12)
        s.addWidget(sep)
        s.addSpacing(12)
        week_head = QHBoxLayout()
        week_head.addWidget(_label("This week", "CardTitle"))
        week_head.addStretch()
        self.week_total = _label("", "Faint")
        week_head.addWidget(self.week_total)
        s.addLayout(week_head)
        self.week_bars = WeekBars()
        s.addWidget(self.week_bars)
        grid.addWidget(stats, 0, 1, 2, 1, Qt.AlignmentFlag.AlignTop)

        # Today's dictations.
        today_box = QVBoxLayout()
        today_box.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(_label("TODAY'S DICTATIONS", "Eyebrow"))
        self.today_count_lbl = _label("", "Faint")
        head.addSpacing(8)
        head.addWidget(self.today_count_lbl)
        head.addStretch()
        see_all = QPushButton("View history")
        _cls(see_all, "Ghost")
        see_all.setCursor(Qt.CursorShape.PointingHandCursor)
        see_all.clicked.connect(lambda: self.sidebar.select(self.HISTORY_PAGE))
        head.addWidget(see_all)
        today_box.addLayout(head)
        self.today_list = DictationList("Nothing yet today. Hold your shortcut anywhere and start talking.")
        self.today_list.copy_requested.connect(self._copy_entry)
        self.today_list.delete_requested.connect(self._delete_entry)
        self.today_list.edit_saved.connect(self._edit_entry)
        today_box.addWidget(self.today_list)
        grid.addLayout(today_box, 1, 0)

        lay.addLayout(grid)
        lay.addStretch()
        return page

    def _update_greeting(self) -> None:
        hour = datetime.now().hour
        part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        self.greeting.setText(f"Good {part}. Get back into the flow with")
        while self.keycaps.count():
            item = self.keycaps.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for i, key in enumerate(_hotkey_parts(self.config.hotkey)):
            if i:
                plus = QLabel("+")
                plus.setStyleSheet(f"font-size: 20px; color: {FAINT};")
                self.keycaps.addWidget(plus, 0, Qt.AlignmentFlag.AlignVCenter)
            cap = QLabel(key)
            cap.setStyleSheet(
                f"background: {ACCENT}; color: {ACCENT_TEXT}; border-radius: 8px;"
                " padding: 2px 10px 3px 10px; font-size: 20px; font-weight: 600;"
            )
            cap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.keycaps.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
        verb = "Hold" if self.config.trigger_mode == "hold" else "Press"
        keys = " + ".join(_hotkey_parts(self.config.hotkey))
        end = "Release to paste." if self.config.trigger_mode == "hold" else "Press again to paste."
        self.quick_hint.setText(f"{verb} {keys} in any app and speak. {end}")

    def _replay_home_animations(self) -> None:
        for lbl in (self.stat_words, self.stat_wpm, self.stat_streak):
            lbl.replay()
        self.week_bars.replay()

    # ----- history ---------------------------------------------------------

    def _build_history(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(20)

        head = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        title_col.addWidget(_label("History", "PageTitle"))
        self.history_sub = _label("", "Muted")
        title_col.addWidget(self.history_sub)
        head.addLayout(title_col)
        head.addStretch()
        clear_btn = QPushButton("Clear all")
        _cls(clear_btn, "Ghost")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_history)
        head.addWidget(clear_btn, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(head)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search your dictations")
        self.search_input.addAction(svg_to_icon(SEARCH_SVG, size=32, color=FAINT), QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.textChanged.connect(lambda: self._render_history(animate=False))
        lay.addWidget(self.search_input)

        self.history_groups = QVBoxLayout()
        self.history_groups.setSpacing(22)
        lay.addLayout(self.history_groups)
        lay.addStretch()
        return page

    def _render_history(self, animate: bool) -> None:
        while self.history_groups.count():
            item = self.history_groups.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        query = self.search_input.text().strip().lower()
        entries = [e for e in self.history.entries if query in e.text.lower()] if query else list(self.history.entries)

        if not entries:
            msg = "No matches." if query else "Your dictations will show up here."
            empty = DictationList(msg)
            empty.set_entries([])
            self.history_groups.addWidget(empty)
            return

        today = date.today()
        groups: dict[str, list[HistoryEntry]] = {}
        for entry in entries:
            day = _entry_date(entry)
            if day == today:
                key = "TODAY"
            elif day == today - timedelta(days=1):
                key = "YESTERDAY"
            elif day is not None:
                key = day.strftime("%A, %d %B").upper()
            else:
                key = "EARLIER"
            groups.setdefault(key, []).append(entry)

        for key, items in groups.items():
            box = QWidget()
            b = QVBoxLayout(box)
            b.setContentsMargins(0, 0, 0, 0)
            b.setSpacing(10)
            b.addWidget(_label(key, "Eyebrow"))
            lst = DictationList("")
            lst.copy_requested.connect(self._copy_entry)
            lst.delete_requested.connect(self._delete_entry)
            lst.edit_saved.connect(self._edit_entry)
            lst.set_entries(items, animate=animate)
            b.addWidget(lst)
            self.history_groups.addWidget(box)

    # ----- language & style ------------------------------------------------

    def _build_style(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(_label("Language & style", "PageTitle"))
        lay.addWidget(_label("How your words are written.", "Muted"))
        lay.addSpacing(6)

        grid = QGridLayout()
        grid.setSpacing(14)
        self.lang_cards: dict[str, LanguageCard] = {}
        for i, (mode, title, desc, sample) in enumerate(LANGUAGES):
            card = LanguageCard(mode, title, desc, sample)
            card.clicked.connect(self._on_language_changed)
            grid.addWidget(card, i // 2, i % 2)
            self.lang_cards[mode] = card
        lay.addLayout(grid)
        lay.addSpacing(10)

        lay.addWidget(_label("CLEANUP", "Eyebrow"))
        cleanup = self._settings_card()
        self.chk_fillers = ToggleSwitch()
        self.chk_punct = ToggleSwitch()
        self._add_setting_row(cleanup, "Remove filler words", "Drops um, uh, matlab, toh.", self.chk_fillers)
        self._add_setting_row(cleanup, "Smart punctuation", "", self.chk_punct)
        self.vocab_input = QLineEdit()
        self.vocab_input.setPlaceholderText("Product names, people, jargon")
        self.vocab_input.setMinimumWidth(300)
        self._add_setting_row(
            cleanup,
            "Custom words",
            "",
            self.vocab_input,
        )
        lay.addWidget(cleanup)
        for chk in (self.chk_fillers, self.chk_punct):
            chk.toggled.connect(self._schedule_save)
        self.vocab_input.textChanged.connect(self._schedule_save)
        lay.addStretch()
        return page

    # ----- commands --------------------------------------------------------

    COMMAND_EXAMPLES = [
        ("Change the tone", ["Make it formal", "Make it friendlier"]),
        ("Shorten or expand", ["Shorten this to one line", "Add more detail"]),
        ("Fix mistakes", ["Fix the grammar and spelling", "Make it clearer"]),
        ("Translate", ["Translate to Hindi", "Write this in Hinglish"]),
        ("Format", ["Turn this into bullet points", "Make it an email"]),
        ("Write from scratch", ["Write a leave application for tomorrow", "Reply saying I'll join at 5"]),
    ]

    PC_ACTIONS = [
        "Search YouTube for lofi music",
        "Find my resume",
        "Send a WhatsApp message",
        "Open Notepad and write a poem",
        "Open WhatsApp",
        "Go to gmail.com",
        "Pause the music",
        "Volume up",
        "Lock my PC",
    ]

    ASK_EXAMPLES = [
        ("Quick answers", ["What is the capital of Australia?", "How many grams in a pound?"]),
        ("Maths", ["What is 18% of 2,450?", "Split 3,600 between 4 people"]),
        ("About selected text", ["What does this mean?", "Is this email polite enough?"]),
    ]

    def _page(self, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(_label(title, "PageTitle"))
        lay.addWidget(_label(subtitle, "Muted", wrap=True))
        lay.addSpacing(6)
        return page, lay

    @staticmethod
    def _phrase(text: str) -> QLabel:
        q = _label(f"\u201c{text}\u201d", wrap=True)
        q.setStyleSheet(f"font-family: {SERIF}; font-size: 15px; color: {TEXT};")
        return q

    def _example_grid(self, examples: list[tuple[str, list[str]]]) -> QGridLayout:
        grid = QGridLayout()
        grid.setSpacing(14)
        for i, (title, phrases) in enumerate(examples):
            card = QFrame()
            _cls(card, "Card")
            v = QVBoxLayout(card)
            v.setContentsMargins(16, 14, 16, 14)
            v.setSpacing(6)
            t = _label(title)
            t.setStyleSheet("font-size: 14px; font-weight: 600;")
            v.addWidget(t)
            for phrase in phrases:
                v.addWidget(self._phrase(phrase))
            v.addStretch()
            grid.addWidget(card, i // 3, i % 3)
        return grid

    def _build_commands(self) -> QWidget:
        page, lay = self._page("Commands", "Select text, hold the shortcut and say what to change.")

        steps = QHBoxLayout()
        steps.setSpacing(14)
        self.cmd_step_keys = _label("")
        for number, title in (("1", _label("Select text")), ("2", self.cmd_step_keys), ("3", _label("Say what to change"))):
            card = QFrame()
            _cls(card, "Card")
            v = QHBoxLayout(card)
            v.setContentsMargins(18, 16, 18, 16)
            v.setSpacing(12)
            badge = QLabel(number)
            badge.setFixedSize(26, 26)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(
                f"background: {ACCENT}; color: {ACCENT_TEXT}; border-radius: 13px; font-size: 13px; font-weight: 600;"
            )
            v.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            title.setStyleSheet("font-size: 15px; font-weight: 600;")
            title.setWordWrap(True)
            v.addWidget(title, 1)
            steps.addWidget(card, 1)
        lay.addLayout(steps)
        lay.addSpacing(10)

        lay.addWidget(_label("SHORTCUT", "Eyebrow"))
        sc = self._settings_card()
        self.command_combo = QComboBox()
        self.command_combo.setMinimumWidth(200)
        for preset in COMMAND_HOTKEY_PRESETS:
            label = " + ".join(_hotkey_parts(preset)) if preset else "Off"
            self.command_combo.addItem(label, preset)
        self.command_combo.currentIndexChanged.connect(self._schedule_save)
        self._add_setting_row(sc, "Command shortcut", "", self.command_combo)
        lay.addWidget(sc)
        lay.addSpacing(10)

        lay.addWidget(_label("TRY SAYING", "Eyebrow"))
        lay.addLayout(self._example_grid(self.COMMAND_EXAMPLES))
        lay.addStretch()
        return page

    def _build_ask(self) -> QWidget:
        page, lay = self._page("Ask & Control", "Ask a question or tell your PC what to do.")

        lay.addWidget(_label("SHORTCUT", "Eyebrow"))
        sc = self._settings_card()
        self.ask_combo = QComboBox()
        self.ask_combo.setMinimumWidth(260)
        for preset in ASK_HOTKEY_PRESETS:
            self.ask_combo.addItem(" + ".join(_hotkey_parts(preset)) if preset else "Same as commands", preset)
        self.ask_combo.currentIndexChanged.connect(self._schedule_save)
        self._add_setting_row(sc, "Ask shortcut", "", self.ask_combo)
        lay.addWidget(sc)
        lay.addSpacing(10)

        lay.addWidget(_label("TRY ASKING", "Eyebrow"))
        lay.addLayout(self._example_grid(self.ASK_EXAMPLES))
        lay.addSpacing(10)

        lay.addWidget(_label("CONTROL YOUR PC", "Eyebrow"))
        pc = QFrame()
        _cls(pc, "Card")
        pg = QGridLayout(pc)
        pg.setContentsMargins(20, 16, 20, 16)
        pg.setHorizontalSpacing(24)
        pg.setVerticalSpacing(12)
        for col in range(3):
            pg.setColumnStretch(col, 1)
        for i, phrase in enumerate(self.PC_ACTIONS):
            pg.addWidget(self._phrase(phrase), i // 3, i % 3)
        lay.addWidget(pc)
        lay.addWidget(_label("It never deletes files or sends messages for you.", "Faint"))
        lay.addSpacing(10)

        lay.addWidget(_label("WHATSAPP CONTACTS", "Eyebrow"))
        wc = QFrame()
        _cls(wc, "Card")
        wv = QVBoxLayout(wc)
        wv.setContentsMargins(20, 16, 20, 16)
        self.contacts_input = QPlainTextEdit()
        self.contacts_input.setPlaceholderText("Name: +91 98765 43210\nName: +91 91234 56789")
        self.contacts_input.setFixedHeight(96)
        self.contacts_input.setStyleSheet(
            f"QPlainTextEdit {{ background: {INPUT}; border: 1px solid {LINE}; border-radius: 9px; padding: 6px 8px; }}"
            f"QPlainTextEdit:focus {{ border: 1px solid {FOCUS}; }}"
        )
        self.contacts_input.textChanged.connect(self._schedule_save)
        wv.addWidget(self.contacts_input)
        lay.addWidget(wc)
        lay.addStretch()
        return page

    def _update_command_page(self) -> None:
        keys = " + ".join(_hotkey_parts(self.config.command_hotkey)) if self.config.command_hotkey else ""
        if keys:
            verb = "Hold" if self.config.trigger_mode == "hold" else "Press"
            self.cmd_step_keys.setText(f"{verb} {keys}")
        else:
            self.cmd_step_keys.setText("Turn on the shortcut below")
        same = f"Same as commands ({keys})" if keys else "Same as commands"
        self.ask_combo.setItemText(self.ask_combo.findData(""), same)

    # ----- transcribe a file --------------------------------------------

    def _build_transcribe(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(_label("Transcribe a file", "PageTitle"))
        lay.addWidget(
            _label("Get the text and a summary of any recording.", "Muted", wrap=True)
        )
        lay.addSpacing(6)

        drop = DropZone()
        drop.file_dropped.connect(self._start_file_transcription)
        dv = QVBoxLayout(drop)
        dv.setContentsMargins(24, 34, 24, 34)
        dv.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(svg_to_pixmap(FILE_AUDIO_SVG, size=64, color=MUTED).scaled(
            32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dv.addWidget(icon)
        head = _label("Drop an audio or video file here")
        head.setStyleSheet("font-size: 15px; font-weight: 600;")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dv.addWidget(head)
        kinds = _label("MP3, WAV, M4A, OGG, FLAC, MP4, MOV, MKV, WEBM and more", "Faint")
        kinds.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dv.addWidget(kinds)
        self.file_choose_btn = QPushButton("Choose file")
        _cls(self.file_choose_btn, "Primary")
        self.file_choose_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.file_choose_btn.clicked.connect(self._choose_file)
        dv.addWidget(self.file_choose_btn, 0, Qt.AlignmentFlag.AlignCenter)
        self.file_status = _label("", "Muted", wrap=True)
        self.file_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.file_status.hide()
        dv.addWidget(self.file_status)
        lay.addWidget(drop)

        self.file_results = QWidget()
        rv = QVBoxLayout(self.file_results)
        rv.setContentsMargins(0, 8, 0, 0)
        rv.setSpacing(12)
        self.file_title = _label("", "CardTitle", wrap=True)
        rv.addWidget(self.file_title)

        self.file_summary_box = QWidget()
        sv = QVBoxLayout(self.file_summary_box)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(8)
        sv.addWidget(_label("SUMMARY", "Eyebrow"))
        summary_card = QFrame()
        _cls(summary_card, "Card")
        scv = QVBoxLayout(summary_card)
        scv.setContentsMargins(20, 16, 20, 16)
        self.file_summary = QLabel()
        self.file_summary.setWordWrap(True)
        self.file_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.file_summary.setStyleSheet(f"color: {TEXT}; font-size: 14px;")
        scv.addWidget(self.file_summary)
        sv.addWidget(summary_card)
        rv.addWidget(self.file_summary_box)

        rv.addWidget(_label("TRANSCRIPT", "Eyebrow"))
        self.file_transcript = QPlainTextEdit()
        self.file_transcript.setReadOnly(True)
        self.file_transcript.setMinimumHeight(360)
        self.file_transcript.setStyleSheet(
            f"QPlainTextEdit {{ background: {GLASS}; border: 1px solid {LINE}; border-radius: 14px; padding: 14px; }}"
        )
        rv.addWidget(self.file_transcript)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.copy_summary_btn = QPushButton("Copy summary")
        _cls(self.copy_summary_btn, "Ghost")
        self.copy_summary_btn.clicked.connect(lambda: self._copy_text(self._file_result.summary if self._file_result else ""))
        copy_tr = QPushButton("Copy transcript")
        _cls(copy_tr, "Ghost")
        copy_tr.clicked.connect(lambda: self._copy_text(self._file_result.transcript if self._file_result else ""))
        save_btn = QPushButton("Save as text file")
        _cls(save_btn, "Primary")
        save_btn.clicked.connect(self._save_file_result)
        for b in (self.copy_summary_btn, copy_tr, save_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(b)
        rv.addLayout(buttons)
        self.file_results.hide()
        lay.addWidget(self.file_results)
        lay.addStretch()

        # Keep a result and a running job across a theme switch (which rebuilds the UI).
        if self._file_result is not None:
            self._show_file_result(self._file_result)
        if self._file_worker is not None:
            self._set_file_busy(True, "Working...")
        return page

    def _choose_file(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(filetranscribe.SUPPORTED_EXTS))
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose an audio or video file", str(Path.home()), f"Audio and video ({exts});;All files (*.*)"
        )
        if path:
            self._start_file_transcription(path)

    def _set_file_busy(self, busy: bool, message: str = "") -> None:
        self.file_choose_btn.setEnabled(not busy)
        self.file_choose_btn.setText("Working..." if busy else "Choose file")
        self.file_status.setText(message)
        self.file_status.setVisible(bool(message))

    def _start_file_transcription(self, path: str) -> None:
        if self._file_worker is not None:
            self.toast.show_text("A file is already being transcribed")
            return
        if not filetranscribe.is_supported(path):
            self.toast.show_text("That file type is not supported")
            return
        self._file_name = Path(path).name
        self._set_file_busy(True, f"{self._file_name}: starting...")
        worker = FileTranscribeWorker(path, self.config)
        worker.progress.connect(lambda msg: self._set_file_busy(True, f"{self._file_name}: {msg}"))
        worker.done.connect(self._on_file_done)
        worker.failed.connect(self._on_file_failed)
        worker.finished.connect(self._release_file_worker)
        self._file_worker = worker
        worker.start()

    def _release_file_worker(self) -> None:
        if self._file_worker is not None:
            self._file_worker.deleteLater()
        self._file_worker = None

    def _on_file_done(self, result: object) -> None:
        assert isinstance(result, filetranscribe.FileTranscript)
        self._file_result = result
        self._set_file_busy(False)
        if not result.transcript.strip():
            self.file_status.setText("No speech found in this file.")
            self.file_status.show()
            return
        self._show_file_result(result)
        self.toast.show_text("Transcript ready")

    def _on_file_failed(self, message: str) -> None:
        self._set_file_busy(False, message)

    def _show_file_result(self, result: filetranscribe.FileTranscript) -> None:
        minutes, seconds = divmod(int(round(result.duration_sec)), 60)
        words = len(result.transcript.split())
        self.file_title.setText(f"{self._file_name}  \u00b7  {minutes}:{seconds:02d}  \u00b7  {words:,} words")
        if result.summary:
            self.file_summary.setText(result.summary)
            self.file_summary_box.show()
        else:
            self.file_summary_box.hide()
        self.copy_summary_btn.setVisible(bool(result.summary))
        self.file_transcript.setPlainText(result.transcript)
        self.file_results.show()

    def _copy_text(self, text: str) -> None:
        if text:
            pyperclip.copy(text)
            self.toast.show_text("Copied")

    def _save_file_result(self) -> None:
        result = self._file_result
        if result is None:
            return
        default = Path.home() / "Documents" / (Path(self._file_name).stem + " - transcript.txt")
        path, _ = QFileDialog.getSaveFileName(self, "Save transcript", str(default), "Text file (*.txt)")
        if not path:
            return
        body = result.transcript
        if result.summary:
            body = f"Summary\n\n{result.summary}\n\nTranscript\n\n{result.transcript}"
        try:
            Path(path).write_text(body + "\n", encoding="utf-8")
        except OSError as exc:
            self.toast.show_text(f"Could not save: {exc}")
            return
        self.toast.show_text("Saved")

    # ----- settings --------------------------------------------------------

    def _settings_card(self) -> QFrame:
        card = QFrame()
        _cls(card, "Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(0, 4, 0, 4)
        v.setSpacing(0)
        return card

    def _add_setting_row(self, card: QFrame, title: str, desc: str, control: QWidget) -> None:
        v = card.layout()
        if v.count():
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet(f"background: {LINE}; margin: 0 20px;")
            v.addWidget(line)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(20, 14, 20, 14)
        h.setSpacing(20)
        text = QVBoxLayout()
        text.setSpacing(2)
        t = _label(title)
        t.setStyleSheet("font-size: 14px; font-weight: 500;")
        text.addWidget(t)
        if desc:
            text.addWidget(_label(desc, "Faint", wrap=True))
        h.addLayout(text, 1)
        h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addWidget(row)

    def _build_settings(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(_label("Settings", "PageTitle"))

        lay.addSpacing(6)

        lay.addWidget(_label("APPEARANCE", "Eyebrow"))
        look = self._settings_card()
        self.theme_seg = Segmented([("system", "System"), ("light", "Light"), ("dark", "Dark")])
        self.theme_seg.changed.connect(self._on_theme_changed)
        self._add_setting_row(look, "Theme", "", self.theme_seg)
        self.chk_animated_bg = ToggleSwitch()
        self.chk_animated_bg.toggled.connect(self._on_animated_bg_changed)
        self._add_setting_row(look, "Moving background", "", self.chk_animated_bg)
        self.chk_sounds = ToggleSwitch()
        self.chk_sounds.toggled.connect(self._schedule_save)
        self._add_setting_row(look, "Sound effects", "", self.chk_sounds)
        lay.addWidget(look)

        lay.addWidget(_label("STARTUP", "Eyebrow"))
        boot = self._settings_card()
        self.chk_autostart = ToggleSwitch()
        self.chk_autostart.toggled.connect(self._on_autostart_changed)
        boot_desc = (
            ""
            if autostart.is_supported()
            else "Available in the installed PageFlow app."
        )
        self.chk_autostart.setEnabled(autostart.is_supported())
        self._add_setting_row(boot, "Start with Windows", boot_desc, self.chk_autostart)
        lay.addWidget(boot)

        lay.addWidget(_label("UPDATES", "Eyebrow"))
        upd = self._settings_card()
        self.chk_auto_update = ToggleSwitch()
        self.chk_auto_update.toggled.connect(self._schedule_save)
        self.chk_auto_update.setEnabled(updater.can_update())
        update_desc = (
            f"Version {__version__}"
            if updater.can_update()
            else f"Version {__version__}. Available in the app installed with PageFlow-Setup."
        )
        self._add_setting_row(upd, "Automatic updates", update_desc, self.chk_auto_update)
        self.check_update_btn = QPushButton("Check now")
        _cls(self.check_update_btn, "Ghost")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.clicked.connect(self.check_updates_requested.emit)
        self._add_setting_row(upd, "Check for updates", "", self.check_update_btn)
        lay.addWidget(upd)

        lay.addWidget(_label("OFFLINE", "Eyebrow"))
        off = self._settings_card()
        self.offline_seg = Segmented([("off", "Off"), ("auto", "Auto"), ("always", "Always")])
        self.offline_seg.changed.connect(self._schedule_save)
        self._add_setting_row(
            off,
            "Offline mode",
            "Auto: used when there is no internet. Always: your voice stays on this PC.",
            self.offline_seg,
        )
        self.offline_model_seg = Segmented([("base", "Base"), ("small", "Small")])
        self.offline_model_seg.changed.connect(self._schedule_save)
        installed = offline.installed_sizes()
        model_desc = (
            "Small is better for Hinglish. Base is faster."
            if installed
            else f"No model found in {offline.models_dir()}."
        )
        self._add_setting_row(off, "Offline model", model_desc, self.offline_model_seg)
        lay.addWidget(off)

        # Provider.
        lay.addWidget(_label("TRANSCRIPTION", "Eyebrow"))
        prov = self._settings_card()
        self.provider_seg = Segmented([("gemini", "Google Gemini"), ("openrouter", "OpenRouter")])
        self.provider_seg.changed.connect(self._on_provider_changed)
        self._add_setting_row(prov, "Provider", "", self.provider_seg)

        key_wrap = QWidget()
        kw = QHBoxLayout(key_wrap)
        kw.setContentsMargins(0, 0, 0, 0)
        kw.setSpacing(6)
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setMinimumWidth(300)
        self.api_key_input.textChanged.connect(self._schedule_save)
        kw.addWidget(self.api_key_input)
        self.toggle_key_btn = QPushButton()
        _cls(self.toggle_key_btn, "Icon")
        self.toggle_key_btn.setIcon(svg_to_icon(EYE_SVG, size=32, color=MUTED))
        self.toggle_key_btn.setIconSize(QSize(16, 16))
        self.toggle_key_btn.setToolTip("Show or hide the key")
        self.toggle_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_key_btn.clicked.connect(self._toggle_key_visibility)
        kw.addWidget(self.toggle_key_btn)
        self._add_setting_row(prov, "API key", "Stored only on this PC.", key_wrap)

        model_wrap = QWidget()
        mw = QHBoxLayout(model_wrap)
        mw.setContentsMargins(0, 0, 0, 0)
        mw.setSpacing(8)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setMinimumWidth(240)
        self.model_combo.currentTextChanged.connect(self._schedule_save)
        mw.addWidget(self.model_combo)
        self.refresh_models_btn = QPushButton("Refresh")
        _cls(self.refresh_models_btn, "Ghost")
        self.refresh_models_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_models_btn.clicked.connect(self._run_model_fetch)
        mw.addWidget(self.refresh_models_btn)
        self.test_conn_btn = QPushButton("Test")
        _cls(self.test_conn_btn, "Ghost")
        self.test_conn_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_conn_btn.clicked.connect(self._run_connection_test)
        mw.addWidget(self.test_conn_btn)
        self._add_setting_row(prov, "Cleanup model", "", model_wrap)
        lay.addWidget(prov)
        self.conn_status_lbl = _label("", "Faint")
        self.conn_status_lbl.setContentsMargins(4, 0, 0, 0)
        self.conn_status_lbl.hide()
        lay.addWidget(self.conn_status_lbl)

        # Shortcut & mic.
        lay.addWidget(_label("SHORTCUT & MICROPHONE", "Eyebrow"))
        sc = self._settings_card()
        self.hotkey_combo = QComboBox()
        self.hotkey_combo.setMinimumWidth(200)
        for preset in HOTKEY_PRESETS:
            self.hotkey_combo.addItem(" + ".join(_hotkey_parts(preset)), preset)
        self.hotkey_combo.currentIndexChanged.connect(self._schedule_save)
        self._add_setting_row(sc, "Dictation shortcut", "", self.hotkey_combo)
        self.trigger_seg = Segmented([("hold", "Hold to talk"), ("toggle", "Press to toggle")])
        self.trigger_seg.changed.connect(self._schedule_save)
        self._add_setting_row(sc, "Shortcut mode", "", self.trigger_seg)
        self.mic_combo = QComboBox()
        self.mic_combo.setMinimumWidth(260)
        self.mic_combo.setMaximumWidth(320)
        self._populate_mics()
        self.mic_combo.currentIndexChanged.connect(self._schedule_save)
        self._add_setting_row(sc, "Microphone", "", self.mic_combo)
        lay.addWidget(sc)

        # Pasting.
        lay.addWidget(_label("PASTING", "Eyebrow"))
        pc = self._settings_card()
        self.chk_autopaste = ToggleSwitch()
        self.chk_restore_clip = ToggleSwitch()
        self._add_setting_row(pc, "Paste automatically", "Off: copy only.", self.chk_autopaste)
        self._add_setting_row(pc, "Restore clipboard", "", self.chk_restore_clip)
        for chk in (self.chk_autopaste, self.chk_restore_clip):
            chk.toggled.connect(self._schedule_save)
        lay.addWidget(pc)
        lay.addStretch()
        return page

    # ----- config <-> UI ---------------------------------------------------

    def _populate_mics(self) -> None:
        self.mic_combo.clear()
        self.mic_combo.addItem("System default", None)
        for dev in list_input_devices():
            self.mic_combo.addItem(dev.name, dev.index)

    def _load_provider_fields(self, provider: ProviderType) -> None:
        self._active_provider = provider
        if provider == "gemini":
            key, models, current = self.config.gemini_api_key, GEMINI_MODELS, self.config.gemini_model
            self.api_key_input.setPlaceholderText("Paste your Gemini API key")
        else:
            key, models, current = self.config.openrouter_api_key, OPENROUTER_MODELS, self.config.openrouter_model
            self.api_key_input.setPlaceholderText("Paste your OpenRouter API key")
        self.api_key_input.setText(key)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        self.model_combo.setCurrentText(current)
        self._set_status("", MUTED)

    def _load_from_config(self) -> None:
        was_loading = self._loading
        self._loading = True
        self.provider_seg.set_value(self.config.provider)
        self._load_provider_fields(self.config.provider)
        self._apply_language(self.config.language_mode, animate=False)
        idx = self.hotkey_combo.findData(self.config.hotkey)
        if idx >= 0:
            self.hotkey_combo.setCurrentIndex(idx)
        idx = self.command_combo.findData(self.config.command_hotkey)
        if idx >= 0:
            self.command_combo.setCurrentIndex(idx)
        idx = self.ask_combo.findData(self.config.ask_hotkey)
        self.ask_combo.setCurrentIndex(max(0, idx))
        if self.contacts_input.toPlainText() != self.config.whatsapp_contacts:
            self.contacts_input.setPlainText(self.config.whatsapp_contacts)
        self.trigger_seg.set_value(self.config.trigger_mode)
        idx = self.mic_combo.findData(self.config.mic_device_index)
        if idx >= 0:
            self.mic_combo.setCurrentIndex(idx)
        self.chk_autopaste.setChecked(self.config.auto_paste)
        self.chk_restore_clip.setChecked(self.config.restore_clipboard)
        self.chk_fillers.setChecked(self.config.remove_fillers)
        self.chk_punct.setChecked(self.config.smart_punctuation)
        self.vocab_input.setText(self.config.custom_vocabulary)
        self.theme_seg.set_value(self.config.theme if self.config.theme in ("system", "light", "dark") else "system")
        self.chk_animated_bg.setChecked(self.config.animated_background)
        self.chk_sounds.setChecked(self.config.sound_effects)
        self.chk_auto_update.setChecked(self.config.auto_update)
        self.chk_autostart.setChecked(autostart.is_enabled())
        self.offline_seg.set_value(self.config.offline_mode if self.config.offline_mode in ("off", "auto", "always") else "auto")
        self.offline_model_seg.set_value(self.config.offline_model if self.config.offline_model in offline.OFFLINE_SIZES else "small")
        self._loading = was_loading
        self._refresh_meta()

    def _apply_language(self, mode: str, animate: bool) -> None:
        self.home_lang.set_value(mode, animate=animate)
        for m, card in self.lang_cards.items():
            card.set_selected(m == mode)

    def _refresh_meta(self) -> None:
        self._update_greeting()
        self._update_command_page()
        lang = dict((m, t) for m, t, *_ in LANGUAGES).get(self.config.language_mode, "Auto")
        self.sidebar.set_status(self.config.hotkey, lang, bool(self.config.active_api_key()))

    def _on_language_changed(self, mode: str) -> None:
        self._apply_language(mode, animate=True)
        self.config.language_mode = mode  # type: ignore[assignment]
        self._schedule_save()

    def _on_provider_changed(self, provider: str) -> None:
        self._store_provider_fields()
        self._loading = True
        self._load_provider_fields(provider)  # type: ignore[arg-type]
        self._loading = False
        self._schedule_save()

    def _store_provider_fields(self) -> None:
        key = self.api_key_input.text().strip()
        model = self.model_combo.currentText().strip()
        if self._active_provider == "gemini":
            self.config.gemini_api_key = key
            self.config.gemini_model = model or GEMINI_MODELS[0]
        else:
            self.config.openrouter_api_key = key
            self.config.openrouter_model = model or OPENROUTER_MODELS[0]

    def show_update_status(self, message: str) -> None:
        """Result of a manual update check, shown as a toast when the window is open."""
        if self.isVisible():
            self.toast.show_text(message)

    def sync_language_badge(self, mode: LanguageMode) -> None:
        """Called by the app when the language is switched from the pill or tray."""
        self._apply_language(mode, animate=self.isVisible())
        self._refresh_meta()

    def _schedule_save(self, *_: object) -> None:
        if not self._loading:
            self._save_timer.start()

    def _save_settings(self) -> None:
        self._store_provider_fields()
        self.config.provider = self._active_provider
        self.config.hotkey = str(self.hotkey_combo.currentData() or "ctrl+space")
        command = self.command_combo.currentData()
        self.config.command_hotkey = str(command) if command is not None else ""
        self.config.whatsapp_contacts = self.contacts_input.toPlainText().strip()
        ask = self.ask_combo.currentData()
        self.config.ask_hotkey = str(ask) if ask is not None else ""
        self.config.trigger_mode = self.trigger_seg.value()  # type: ignore[assignment]
        self.config.mic_device_index = self.mic_combo.currentData()
        self.config.auto_paste = self.chk_autopaste.isChecked()
        self.config.restore_clipboard = self.chk_restore_clip.isChecked()
        self.config.remove_fillers = self.chk_fillers.isChecked()
        self.config.smart_punctuation = self.chk_punct.isChecked()
        self.config.custom_vocabulary = self.vocab_input.text().strip()
        self.config.theme = self.theme_seg.value()
        self.config.animated_background = self.chk_animated_bg.isChecked()
        self.config.sound_effects = self.chk_sounds.isChecked()
        self.config.auto_update = self.chk_auto_update.isChecked()
        self.config.offline_mode = self.offline_seg.value()
        self.config.offline_model = self.offline_model_seg.value()
        self.config.save()
        self._refresh_meta()
        self.config_updated.emit(self.config)
        self.toast.show_text("Saved")

    def _toggle_key_visibility(self) -> None:
        hidden = self.api_key_input.echoMode() == QLineEdit.EchoMode.Password
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)

    def _run_connection_test(self) -> None:
        self.test_conn_btn.setEnabled(False)
        self._set_status("Testing connection...", MUTED)
        self._test_worker = ConnectionTestWorker(
            self._active_provider, self.api_key_input.text().strip(), self.model_combo.currentText().strip()
        )
        self._test_worker.finished_result.connect(self._on_connection_test_done)
        self._test_worker.start()

    def _set_status(self, text: str, color: str) -> None:
        self.conn_status_lbl.setStyleSheet(f"color: {color};")
        self.conn_status_lbl.setText(text)
        self.conn_status_lbl.setVisible(bool(text))

    def _on_connection_test_done(self, ok: bool, msg: str) -> None:
        self.test_conn_btn.setEnabled(True)
        self._set_status(msg, GOOD if ok else DANGER)

    def _run_model_fetch(self) -> None:
        self.refresh_models_btn.setEnabled(False)
        self._set_status("Fetching available models...", MUTED)
        self._fetch_worker = ModelFetchWorker(self._active_provider, self.api_key_input.text().strip())
        self._fetch_worker.finished_models.connect(self._on_model_fetch_done)
        self._fetch_worker.start()

    def _on_model_fetch_done(self, models: list[str], msg: str) -> None:
        self.refresh_models_btn.setEnabled(True)
        if models:
            current = self.model_combo.currentText().strip()
            self._loading = True
            self.model_combo.clear()
            self.model_combo.addItems(models)
            if current:
                self.model_combo.setCurrentText(current)
            self._loading = False
        self._set_status(msg, GOOD if models else DANGER)

    # ----- history actions -------------------------------------------------

    def refresh_history(self, animate: bool = True) -> None:
        stats = compute_stats(self.history.entries)
        self.stat_words.set_value(stats.total_words, animate=animate)
        self.stat_wpm.set_value(stats.wpm, animate=animate)
        self.stat_streak.set_value(stats.streak_days, animate=animate)
        self.week_bars.set_data(stats.week_words, stats.week_labels)
        self.week_total.setText(f"{sum(stats.week_words):,} words")
        if animate:
            self.week_bars.replay()
        else:
            self.week_bars._grow = 1.0

        today = date.today()
        todays = [e for e in self.history.entries if _entry_date(e) == today]
        self.today_list.set_entries(todays[:8], animate=animate)
        self.today_count_lbl.setText(f"{stats.today_count}" if stats.today_count else "")
        total = len(self.history.entries)
        self.history_sub.setText(f"{total} dictation{'s' if total != 1 else ''} saved on this PC")
        self._render_history(animate=False)

    def _copy_entry(self, entry: HistoryEntry) -> None:
        pyperclip.copy(entry.text)
        self.toast.show_text("Copied")

    def _edit_entry(self, entry: HistoryEntry, text: str) -> None:
        """Save a corrected dictation and learn the names or terms it fixed."""
        old = entry.text
        self.history.update(entry, text)
        vocab, added = merge_vocabulary(self.config.custom_vocabulary, learned_terms(old, text))
        if added:
            was_loading, self._loading = self._loading, True
            self.vocab_input.setText(vocab)
            self._loading = was_loading
            self._save_settings()  # saves now, and tells the app about the new words
            self.toast.show_text("Learned: " + ", ".join(added))
        else:
            self.toast.show_text("Saved")
        self.refresh_history(animate=False)

    def _delete_entry(self, entry: HistoryEntry) -> None:
        self.history.remove(entry)
        self.refresh_history(animate=False)
        self.toast.show_text("Deleted")

    def _clear_history(self) -> None:
        if not self.history.entries:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Clear history")
        box.setText(f"Delete all {len(self.history.entries)} dictations? This cannot be undone.")
        box.setStandardButtons(QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes)
        box.button(QMessageBox.StandardButton.Yes).setText("Delete all")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.history.clear()
            self.refresh_history(animate=False)
            self.toast.show_text("History cleared")

    # ----- appearance --------------------------------------------------------

    def _on_theme_changed(self, choice: str) -> None:
        if self._loading:
            return
        self.config.theme = choice
        self._save_timer.stop()
        self._save_settings()
        QTimer.singleShot(0, self._rebuild_for_theme)

    def _toggle_theme(self) -> None:
        """Sidebar sun/moon button: flip to the opposite of what is showing."""
        self.theme_seg.set_value("light" if IS_DARK else "dark")
        self._on_theme_changed(self.theme_seg.value())

    def _on_system_scheme_changed(self, *_: object) -> None:
        if self.config.theme == "system":
            self._rebuild_for_theme()

    def _on_animated_bg_changed(self, on: bool) -> None:
        self.panel.set_animated(on)
        self._schedule_save()

    def _on_autostart_changed(self, on: bool) -> None:
        # Stored in the Windows registry, not config.json: Windows reads it at sign-in.
        if self._loading:
            return
        try:
            autostart.set_enabled(on)
        except OSError as exc:
            self._loading = True
            self.chk_autostart.setChecked(not on)
            self._loading = False
            self.toast.show_text(f"Could not change startup: {exc}")
            return
        self.toast.show_text("PageFlow will start with Windows" if on else "Removed from startup")

    def _rebuild_for_theme(self) -> None:
        page = self.stack.currentIndex()
        apply_theme(self.config.theme)
        self.setStyleSheet(build_qss())
        self._loading = True
        self._build_ui()
        self._load_from_config()
        self._loading = False
        self.refresh_history(animate=False)
        self.sidebar.select(page, animate=False)
        _set_title_bar_theme(self, IS_DARK)
        self.panel.sync_running()
        fade_in(self.centralWidget(), duration=220)

    # ----- window events ---------------------------------------------------

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        _set_title_bar_theme(self, IS_DARK)
        QTimer.singleShot(0, self.panel.sync_running)
        self._refresh_meta()
        if self.stack.currentIndex() == 0:
            self._replay_home_animations()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        self.panel.sync_running()

    def changeEvent(self, event: object) -> None:
        super().changeEvent(event)  # type: ignore[arg-type]
        from PySide6.QtCore import QEvent

        kinds = (QEvent.Type.WindowStateChange, QEvent.Type.ActivationChange)
        if event.type() in kinds and hasattr(self, "panel"):  # type: ignore[attr-defined]
            self.panel.sync_running()
