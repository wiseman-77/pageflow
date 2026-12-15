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
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pyperclip
from PySide6.QtCore import (
    QPoint,
    QPointF,
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QDesktopServices,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QFileDialog,
    QMessageBox,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .audio import list_input_devices
from . import __version__, autostart, memory, offline, tour, updater
from .learning import learned_terms, merge_vocabulary
from . import appstyle, composio, filetranscribe, meetings, providers, snippets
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
from .transcriber import ask_model, fetch_available_models, test_api_connection, transcribe_audio
from .audio import speech_seconds
from .ui_icons import (
    APPS_SVG,
    SNIPPET_SVG,
    app_logo_pixmap,
    ASK_SVG,
    BRAND_BLUE,
    CHECK_SVG,
    CLOSE_SVG,
    COMMAND_SVG,
    COPY_SVG,
    EYE_SVG,
    MEETING_SVG,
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
QPushButton.Primary:disabled {{ background: {SUBTLE}; color: {FAINT}; }}
QPushButton.Ghost {{
    background: transparent; color: {TEXT}; border: 1px solid {LINE};
    border-radius: 10px; padding: 8px 14px; font-weight: 500;
}}
QPushButton.Ghost:hover {{ background: {CARD_HOVER}; border-color: {FOCUS}; }}
QPushButton.Ghost:disabled {{ color: {FAINT}; }}
QPushButton.Soft {{
    background: transparent; color: {MUTED}; border: 1px solid {FOCUS};
    border-radius: 9px; padding: 5px 11px 5px 9px; font-weight: 500; font-size: 13px;
}}
QPushButton.Soft:hover {{ background: {SUBTLE}; color: {TEXT}; }}
QPushButton.Danger {{
    background: {DANGER}; color: #FFFFFF; border-radius: 10px;
    padding: 9px 18px; font-weight: 600;
}}
QPushButton.Danger:hover {{ background: {DANGER}; border: 2px solid #FFFFFF; }}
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


class Toast(QWidget):
    """Frosted glass pill that rises in at the bottom of the panel ("Saved").

    Qt widgets cannot blur what is behind them, so the toast takes a picture
    of the panel area under it, blurs that (shrink, then smooth enlarge) and
    paints it inside the pill with a light tint, a hairline edge and a soft
    shadow, like macOS and iOS notifications.
    """

    RADIUS = 19
    PAD_X = 18
    HEIGHT = 38
    SHADOW = 14  # room around the pill for the shadow
    RISE = 10

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""
        self._ok = True
        self._icon_w = 22
        self._backdrop: QPixmap | None = None
        self._opacity = 0.0
        self._base_y = 0
        f = QFont(self.font())
        f.setPixelSize(13)
        f.setWeight(QFont.Weight.DemiBold)
        self._font = f
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(320)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self.hide()

    # Messages that confirm something worked get a check mark; others are plain notes.
    _OK = re.compile(r"^(Saved|Copied|Deleted|Names updated|Summary ready|Removed|PageFlow will|Updated)")

    def show_text(self, text: str) -> None:
        self._text = text
        self._ok = bool(self._OK.match(text))
        self._icon_w = 22 if self._ok else 0
        fm = QFontMetrics(self._font)
        pill_w = fm.horizontalAdvance(text) + 2 * self.PAD_X + self._icon_w + 6
        m = self.SHADOW
        self.resize(pill_w + 2 * m, self.HEIGHT + 2 * m)
        parent = self.parentWidget()
        if parent is not None:
            # Centered on the whole window, not just the panel beside the sidebar.
            win = self.window()
            x = parent.mapFrom(win, QPoint(win.width() // 2, 0)).x() - self.width() // 2
            x = max(0, min(parent.width() - self.width(), x))
            self._base_y = parent.height() - self.height() - 14
            if not self.isVisible() or self._opacity < 0.05:
                self.move(x, self._base_y + self.RISE)
            # Picture of what is behind the pill, taken while the toast is hidden.
            was_visible = self.isVisible()
            self.hide()
            pill = QRect(x + m, self._base_y + m, pill_w, self.HEIGHT)
            shot = parent.grab(pill)
            small = shot.scaled(max(1, pill_w // 10), max(1, self.HEIGHT // 10),
                                Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._backdrop = small.scaled(pill_w, self.HEIGHT, Qt.AspectRatioMode.IgnoreAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation)
            if was_visible:
                self.show()
        self.show()
        self.raise_()
        self._animate_to(1.0)
        self._hide_timer.start(1500)

    def _fade_out(self) -> None:
        self._animate_to(0.0)

    def _animate_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._opacity)
        self._anim.setEndValue(target)
        self._anim.setDuration(320 if target else 260)
        self._anim.start()

    def _on_anim(self, value: object) -> None:
        self._opacity = float(value)
        if self._opacity <= 0.001 and self._anim.endValue() == 0.0:
            self.hide()
            return
        self.move(self.x(), int(self._base_y + self.RISE * (1.0 - self._opacity)))
        self.update()

    def paintEvent(self, _event: object) -> None:  # noqa: N802 (Qt name)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._opacity)
        m, r = self.SHADOW, self.RADIUS
        pill = QRectF(m, m, self.width() - 2 * m, self.HEIGHT)

        # Soft shadow: a few widening, fading rounded rects under the pill.
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(6, 0, -1):
            spread = i * 2.0
            p.setBrush(QColor(0, 0, 0, int((22 if IS_DARK else 8) / i)))
            p.drawRoundedRect(pill.adjusted(-spread, -spread + 4, spread, spread + 4), r + spread, r + spread)

        path = QPainterPath()
        path.addRoundedRect(pill, r, r)
        p.save()
        p.setClipPath(path)
        if self._backdrop is not None:
            p.drawPixmap(pill.toRect(), self._backdrop)
        # Frosted tint, a little lighter at the top like glass catching light.
        tint = QLinearGradient(pill.topLeft(), pill.bottomLeft())
        if IS_DARK:
            tint.setColorAt(0.0, QColor(72, 72, 80, 170))
            tint.setColorAt(1.0, QColor(38, 38, 44, 185))
        else:
            tint.setColorAt(0.0, QColor(255, 255, 255, 215))
            tint.setColorAt(1.0, QColor(246, 246, 248, 200))
        p.fillPath(path, tint)
        p.restore()

        # Hairline edge: brighter on top, fading down.
        edge = QLinearGradient(pill.topLeft(), pill.bottomLeft())
        edge.setColorAt(0.0, QColor(255, 255, 255, 70 if IS_DARK else 255))
        edge.setColorAt(1.0, QColor(255, 255, 255, 14) if IS_DARK else QColor(0, 0, 0, 28))
        p.setPen(QPen(QBrush(edge), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(pill.adjusted(0.5, 0.5, -0.5, -0.5), r, r)

        # Check mark in a small filled circle, then the text.
        cx, cy = pill.left() + self.PAD_X + 7, pill.center().y()
        if not self._ok:
            cx = -100.0  # drawn off the pill: no icon for plain notes
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(GOOD))
        p.drawEllipse(QPointF(cx, cy), 8, 8)
        tick = QPainterPath()
        tick.moveTo(cx - 3.6, cy + 0.2)
        tick.lineTo(cx - 1.0, cy + 2.8)
        tick.lineTo(cx + 3.8, cy - 2.4)
        p.setPen(QPen(QColor("#FFFFFF"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(tick)
        p.setFont(self._font)
        p.setPen(QColor(TEXT))
        text_rect = pill.adjusted(self.PAD_X + self._icon_w, 0, 0, 0)
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._text)
        p.end()


class _BackgroundJob(QThread):
    """Runs one network call off the UI thread."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:
            self.failed.emit(str(exc))


class KeywordChips(QFrame):
    """Rounded field of keyword chips: type a keyword, press Enter or comma to add it."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Chips")
        self.setStyleSheet(
            f"QFrame#Chips {{ background: {INPUT}; border: 1px solid {LINE}; border-radius: 12px; }}"
        )
        self._words: list[str] = []
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(6, 5, 8, 5)
        self._lay.setSpacing(6)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Add keyword")
        self.edit.setStyleSheet("QLineEdit { background: transparent; border: none; padding: 4px 2px; }")
        self.edit.returnPressed.connect(self._commit)
        self.edit.textEdited.connect(self._on_edit)
        self.edit.editingFinished.connect(self._commit)
        self._lay.addWidget(self.edit, 1)

    def words(self) -> list[str]:
        pending = self._clean(self.edit.text())
        return self._words + ([pending] if pending and pending.lower() not in map(str.lower, self._words) else [])

    def set_words(self, words: list[str]) -> None:
        for w in words:
            self._add(w, notify=False)

    @staticmethod
    def _clean(text: str) -> str:
        # ":" and "|" separate keywords and steps in the saved line.
        return re.sub(r"\s+", " ", text.replace(":", " ").replace("|", " ")).strip()

    def _on_edit(self, text: str) -> None:
        if "," in text:
            for part in text.split(",")[:-1]:
                self._add(part)
            self.edit.setText(text.split(",")[-1])

    def _commit(self) -> None:
        if self.edit.text().strip():
            self._add(self.edit.text())
            self.edit.clear()

    def _add(self, word: str, notify: bool = True) -> None:
        word = self._clean(word)
        if not word or word.lower() in map(str.lower, self._words):
            return
        self._words.append(word)
        chip = QFrame()
        chip.setObjectName("Chip")
        chip.setStyleSheet(
            f"QFrame#Chip {{ background: {SUBTLE}; border: 1px solid {FOCUS}; border-radius: 11px; }}"
            f"QLabel {{ background: transparent; color: {TEXT}; font-size: 13px; font-weight: 500; }}"
        )
        h = QHBoxLayout(chip)
        h.setContentsMargins(10, 3, 4, 3)
        h.setSpacing(2)
        h.addWidget(QLabel(word))
        x = QPushButton()
        x.setFixedSize(18, 18)
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.setIcon(svg_to_icon(CLOSE_SVG, size=24, color=MUTED))
        x.setIconSize(QSize(9, 9))
        x.setStyleSheet(f"QPushButton {{ border: none; border-radius: 9px; background: transparent; }}"
                        f"QPushButton:hover {{ background: {CARD_HOVER}; }}")
        x.setToolTip("Remove keyword")
        x.clicked.connect(lambda _=False, c=chip, w=word: self._remove(c, w))
        h.addWidget(x)
        self._lay.insertWidget(self._lay.count() - 1, chip)
        self.edit.setPlaceholderText("Add another" if self._words else "Add keyword")
        if notify:
            self.changed.emit()

    def _remove(self, chip: QWidget, word: str) -> None:
        self._words = [w for w in self._words if w != word]
        chip.deleteLater()
        self.edit.setPlaceholderText("Add another" if self._words else "Add keyword")
        self.changed.emit()


class RoutineRow(QWidget):
    """Keywords on the left, the website or steps on the right, delete at the end."""

    changed = Signal()
    removed = Signal(object)

    def __init__(self, keywords: list[str] | None = None, target: str = "") -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.chips = KeywordChips()
        self.chips.set_words(keywords or [])
        self.chips.changed.connect(self.changed)
        h.addWidget(self.chips, 5)
        arrow = QLabel("\u2192")
        arrow.setStyleSheet(f"color: {FAINT}; font-size: 16px; background: transparent;")
        h.addWidget(arrow)
        self.target = QLineEdit(target)
        self.target.setPlaceholderText("Website link, or steps like: open Slack, set a 50 minute timer")
        self.target.setStyleSheet("QLineEdit { border-radius: 12px; padding: 9px 12px; }")
        self.target.textChanged.connect(self.changed)
        h.addWidget(self.target, 6)
        delete = QPushButton()
        _cls(delete, "Icon")
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.setIcon(svg_to_icon(TRASH_SVG, size=32, color=MUTED))
        delete.setIconSize(QSize(16, 16))
        delete.setToolTip("Delete this routine")
        delete.clicked.connect(lambda: self.removed.emit(self))
        h.addWidget(delete)

    def line(self) -> str:
        words, target = self.chips.words(), " ".join(self.target.text().split())
        return f"{' | '.join(words)}: {target}" if words and target else ""


class RoutineList(QWidget):
    """Editable routines. Saved as lines "keyword | keyword: link or steps"."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[RoutineRow] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setSpacing(10)
        v.addLayout(self._rows_lay)
        self.add_row()  # one empty row to start with
        add = QPushButton("+  Add routine")
        _cls(add, "Ghost")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(lambda: self.add_row(focus=True))
        v.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)

    @staticmethod
    def parse(text: str) -> list[tuple[list[str], str]]:
        rows = []
        for line in text.splitlines():
            names, sep, target = line.partition(":")
            # "chatgpt:https://..." keeps its link; a bare "https://..." line has no keywords.
            if sep and names.strip() and not names.strip().lower().startswith("http"):
                words = [w.strip() for w in re.split(r"[|,/]", names) if w.strip()]
                rows.append((words, target.strip()))
        return rows

    def text(self) -> str:
        return "\n".join(line for line in (r.line() for r in self._rows) if line)

    def set_text(self, text: str) -> None:
        for row in list(self._rows):
            self._drop(row)
        for words, target in self.parse(text):
            self.add_row(words, target)
        if not self._rows:
            self.add_row()

    def add_row(self, words: list[str] | None = None, target: str = "", focus: bool = False) -> None:
        row = RoutineRow(words, target)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self._rows.append(row)
        self._rows_lay.addWidget(row)
        if focus:
            row.chips.edit.setFocus()

    def _drop(self, row: RoutineRow) -> None:
        self._rows.remove(row)
        row.setParent(None)
        row.deleteLater()

    def _remove(self, row: RoutineRow) -> None:
        self._drop(row)
        if not self._rows:
            self.add_row()
        self.changed.emit()


class ContactRow(QWidget):
    """Name, WhatsApp number and email in rounded boxes, delete at the end."""

    changed = Signal()
    removed = Signal(object)

    def __init__(self, name: str = "", number: str = "", email: str = "") -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.fields = []
        for value, hint, stretch in ((name, "Name", 3), (number, "WhatsApp number", 4), (email, "Email", 5)):
            edit = QLineEdit(value)
            edit.setPlaceholderText(hint)
            edit.setStyleSheet("QLineEdit { border-radius: 12px; padding: 9px 12px; }")
            edit.textChanged.connect(self.changed)
            h.addWidget(edit, stretch)
            self.fields.append(edit)
        self.name, self.number, self.email = self.fields
        delete = QPushButton()
        _cls(delete, "Icon")
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.setIcon(svg_to_icon(TRASH_SVG, size=32, color=MUTED))
        delete.setIconSize(QSize(16, 16))
        delete.setToolTip("Delete this contact")
        delete.clicked.connect(lambda: self.removed.emit(self))
        h.addWidget(delete)

    def line(self) -> str:
        name = self.name.text().replace(":", " ").strip()
        rest = ", ".join(v for v in (self.number.text().strip(), self.email.text().strip()) if v)
        return f"{name}: {rest}" if name and rest else ""


class ContactList(QWidget):
    """Editable contacts, saved as lines "Name: number, email" (what the actions read)."""

    changed = Signal()
    _EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[ContactRow] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setSpacing(10)
        v.addLayout(self._rows_lay)
        self.add_row()
        add = QPushButton("+  Add contact")
        _cls(add, "Ghost")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(lambda: self.add_row(focus=True))
        v.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)

    @classmethod
    def parse(cls, text: str) -> list[tuple[str, str, str]]:
        rows = []
        for line in text.splitlines():
            name, sep, rest = line.partition(":")
            if not sep:
                name, sep, rest = line.partition("=")
            if not (sep and name.strip()):
                continue
            match = cls._EMAIL.search(rest)
            email = match.group(0) if match else ""
            number = rest.replace(email, "").strip(" ,;") if email else rest.strip(" ,;")
            rows.append((name.strip(), number, email))
        return rows

    def text(self) -> str:
        return "\n".join(line for line in (r.line() for r in self._rows) if line)

    def set_text(self, text: str) -> None:
        for row in list(self._rows):
            self._drop(row)
        for name, number, email in self.parse(text):
            self.add_row(name, number, email)
        if not self._rows:
            self.add_row()

    def add_row(self, name: str = "", number: str = "", email: str = "", focus: bool = False) -> None:
        row = ContactRow(name, number, email)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self._rows.append(row)
        self._rows_lay.addWidget(row)
        if focus:
            row.name.setFocus()

    def _drop(self, row: ContactRow) -> None:
        self._rows.remove(row)
        row.setParent(None)
        row.deleteLater()

    def _remove(self, row: ContactRow) -> None:
        self._drop(row)
        if not self._rows:
            self.add_row()
        self.changed.emit()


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


class SnippetRow(QWidget):
    """Phrases to say on the left, the text to type on the right, delete at the end."""

    changed = Signal()
    removed = Signal(object)

    def __init__(self, triggers: list[str] | None = None, text: str = "") -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.chips = KeywordChips()
        self.chips.edit.setPlaceholderText("Add phrase")
        self.chips.set_words(triggers or [])
        self.chips.changed.connect(self.changed)
        h.addWidget(self.chips, 4, Qt.AlignmentFlag.AlignTop)
        arrow = QLabel("\u2192")
        arrow.setStyleSheet(f"color: {FAINT}; font-size: 16px; background: transparent; padding-top: 8px;")
        h.addWidget(arrow, 0, Qt.AlignmentFlag.AlignTop)
        self.text = QPlainTextEdit(text)
        self.text.setPlaceholderText("The text to type. It can have several lines.")
        self.text.setFixedHeight(76)
        self.text.setStyleSheet("QPlainTextEdit { border-radius: 12px; padding: 6px 8px; }")
        self.text.textChanged.connect(self.changed)
        h.addWidget(self.text, 6)
        delete = QPushButton()
        _cls(delete, "Icon")
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.setIcon(svg_to_icon(TRASH_SVG, size=32, color=MUTED))
        delete.setIconSize(QSize(16, 16))
        delete.setToolTip("Delete this snippet")
        delete.clicked.connect(lambda: self.removed.emit(self))
        h.addWidget(delete, 0, Qt.AlignmentFlag.AlignTop)

    def item(self) -> dict | None:
        words, text = self.chips.words(), self.text.toPlainText().strip("\n")
        return {"triggers": words, "text": text} if words and text.strip() else None


class SnippetList(QWidget):
    """Editable snippets, saved as [{"triggers": [...], "text": "..."}]."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[SnippetRow] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setSpacing(12)
        v.addLayout(self._rows_lay)
        self.add_row()
        add = QPushButton("+  Add snippet")
        _cls(add, "Ghost")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(lambda: self.add_row(focus=True))
        v.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)

    def items(self) -> list[dict]:
        return [i for i in (r.item() for r in self._rows) if i]

    def set_items(self, items: object) -> None:
        for row in list(self._rows):
            self._drop(row)
        for item in snippets.clean(items):
            self.add_row(item["triggers"], item["text"])
        if not self._rows:
            self.add_row()

    def add_row(self, triggers: list[str] | None = None, text: str = "", focus: bool = False) -> None:
        row = SnippetRow(triggers, text)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self._rows.append(row)
        self._rows_lay.addWidget(row)
        if focus:
            row.chips.edit.setFocus()

    def _drop(self, row: SnippetRow) -> None:
        self._rows.remove(row)
        row.setParent(None)
        row.deleteLater()

    def _remove(self, row: SnippetRow) -> None:
        self._drop(row)
        if not self._rows:
            self.add_row()
        self.changed.emit()


class AppStyleRow(QWidget):
    """An app (pick one or type a name) and the style to write in there."""

    changed = Signal()
    removed = Signal(object)

    def __init__(self, app: str = "", style: str = "casual") -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.app = QComboBox()
        self.app.setEditable(True)
        self.app.addItems(list(appstyle.KNOWN_APPS))
        self.app.setCurrentText(app)
        self.app.lineEdit().setPlaceholderText("App name")
        self.app.currentTextChanged.connect(self.changed)
        h.addWidget(self.app, 5)
        arrow = QLabel("\u2192")
        arrow.setStyleSheet(f"color: {FAINT}; font-size: 16px; background: transparent;")
        h.addWidget(arrow)
        self.style_combo = QComboBox()
        for key, name in appstyle.STYLES.items():
            self.style_combo.addItem(f"{name}  \u00b7  {appstyle.STYLE_HINTS[key]}", key)
        self.style_combo.setCurrentIndex(max(0, self.style_combo.findData(style)))
        self.style_combo.currentIndexChanged.connect(self.changed)
        h.addWidget(self.style_combo, 6)
        delete = QPushButton()
        _cls(delete, "Icon")
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.setIcon(svg_to_icon(TRASH_SVG, size=32, color=MUTED))
        delete.setIconSize(QSize(16, 16))
        delete.setToolTip("Remove this app")
        delete.clicked.connect(lambda: self.removed.emit(self))
        h.addWidget(delete)

    def item(self) -> dict | None:
        app = self.app.currentText().strip()
        return {"app": app, "style": self.style_combo.currentData()} if app else None


class AppStyleList(QWidget):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[AppStyleRow] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setSpacing(10)
        v.addLayout(self._rows_lay)
        add = QPushButton("+  Add app")
        _cls(add, "Ghost")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(lambda: self.add_row("", "casual"))
        v.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)

    def items(self) -> list[dict]:
        return [i for i in (r.item() for r in self._rows) if i]

    def set_items(self, items: object) -> None:
        for row in list(self._rows):
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()
        for item in appstyle.clean(items):
            self.add_row(item["app"], item["style"])

    def add_row(self, app: str, style: str) -> None:
        row = AppStyleRow(app, style)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self._rows.append(row)
        self._rows_lay.addWidget(row)

    def _remove(self, row: AppStyleRow) -> None:
        self._rows.remove(row)
        row.setParent(None)
        row.deleteLater()
        self.changed.emit()


class TasksDialog(QDialog):
    """Pick which action items to keep, edit them, and choose where they go."""

    DESTINATIONS = [("reminders", "PageFlow reminders"), ("todoist", "Todoist"), ("googletasks", "Google Tasks")]

    def __init__(self, items: list[dict], title: str, dashboard: "DashboardWindow") -> None:
        super().__init__(dashboard)
        self.dashboard, self.title = dashboard, title
        self.setWindowTitle("Add tasks")
        self.setMinimumWidth(620)
        self.setStyleSheet(dashboard.styleSheet() + f"QDialog {{ background: {BG}; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 22, 24, 20)
        v.setSpacing(12)
        head = _label("Action items", "PageTitle")
        head.setStyleSheet("font-size: 20px; font-weight: 650;")
        v.addWidget(head)
        v.addWidget(_label(f"From {title}. Untick any you do not want, or fix the wording.", "Muted", wrap=True))
        self.rows: list[tuple[QCheckBox, QLineEdit, QLineEdit, dict]] = []
        for item in items:
            row = QHBoxLayout()
            row.setSpacing(10)
            check = QCheckBox()
            owner = item.get("owner", "").lower()
            check.setChecked(owner in ("", "you", "me") or not owner)
            text = QLineEdit(item["task"])
            text.setStyleSheet("QLineEdit { border-radius: 10px; padding: 7px 10px; }")
            due = QLineEdit(item.get("due", "").replace("T", " "))
            due.setPlaceholderText("No date")
            due.setFixedWidth(150)
            due.setStyleSheet("QLineEdit { border-radius: 10px; padding: 7px 10px; }")
            row.addWidget(check)
            row.addWidget(text, 1)
            if item.get("owner") and owner not in ("you", "me"):
                who = _label(item["owner"], "Faint")
                who.setToolTip("Who it was given to")
                row.addWidget(who)
            row.addWidget(due)
            v.addLayout(row)
            self.rows.append((check, text, due, item))
        v.addSpacing(6)
        bottom = QHBoxLayout()
        bottom.addWidget(_label("Add to", "Muted"))
        self.where = QComboBox()
        for key, name in self.DESTINATIONS:
            self.where.addItem(name, key)
        self.where.setMinimumWidth(200)
        bottom.addWidget(self.where)
        bottom.addStretch()
        cancel = QPushButton("Cancel")
        _cls(cancel, "Ghost")
        cancel.clicked.connect(self.reject)
        add = QPushButton("Add")
        _cls(add, "Primary")
        add.clicked.connect(self._add)
        for b in (cancel, add):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(cancel)
        bottom.addWidget(add)
        v.addLayout(bottom)

    def chosen(self) -> list[dict]:
        out = []
        for check, text, due, _item in self.rows:
            if not check.isChecked() or not text.text().strip():
                continue
            when = due.text().strip().replace(" ", "T", 1)
            try:
                datetime.fromisoformat(when) if when else None
            except ValueError:
                when = ""
            out.append({"task": text.text().strip(), "due": when})
        return out

    def _add(self) -> None:
        items = self.chosen()
        if not items:
            self.reject()
            return
        self.dashboard.add_tasks(self.where.currentData(), items, self.title)
        self.accept()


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
                ("Snippets", SNIPPET_SVG),
                ("Commands", COMMAND_SVG),
                ("Ask && Control", ASK_SVG),
                ("Apps", APPS_SVG),
                ("Transcribe", FILE_AUDIO_SVG),
                ("Summarize", MEETING_SVG),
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


LIVE_CHUNK_MS = 15000  # how often a chunk of the call goes to the live transcript


class MeetingSummaryWorker(QThread):
    progress = Signal(str, str)  # meeting id, message
    done = Signal(object)  # Meeting

    def __init__(self, meeting: meetings.Meeting, config: AppConfig, relabel: bool = False) -> None:
        super().__init__()
        self.meeting = meeting
        self.config = config
        self.relabel = relabel  # only update names and the summary from the saved transcript
        self.relabel_error = ""

    def run(self) -> None:
        m = self.meeting
        progress = lambda msg: self.progress.emit(m.id, msg)  # noqa: E731
        context = filetranscribe.meeting_context(m.participants, m.notes)
        if self.relabel:
            try:
                result = filetranscribe.relabel_meeting(m.transcript, self.config, progress, context)
                title, summary = meetings.split_title(result.summary)
                transcript, summary = meetings.label_you(result.transcript, summary, m.timeline)
                if summary:
                    m.title, m.summary, m.transcript, m.model = title or m.title, summary, transcript, result.model
                    m.save()
            except Exception as exc:
                self.relabel_error = str(exc) or "Could not update the summary."
            self.done.emit(m)
            return
        try:
            if m.input_path.suffix.lower() in filetranscribe.SUPPORTED_EXTS:
                result = filetranscribe.transcribe_file(
                    m.input_path, self.config, progress, kind="meeting", context=context
                )
                result.transcript, result.summary = meetings.label_you(result.transcript, result.summary, m.timeline)
            else:
                result = filetranscribe.summarize_document(m.input_path, self.config, progress)
            title, summary = meetings.split_title(result.summary)
            m.title = m.title or title
            m.summary, m.transcript, m.model, m.error = summary, result.transcript, result.model, ""
            m.duration_sec = result.duration_sec or m.duration_sec
            if m.title.lower() == "empty file":
                m.title, m.summary, m.error = "", "", "There is nothing to summarize in this file."
            if not m.done:
                m.error = "No speech was found in this recording."
            elif not m.summary:
                # Offline transcript only: keep the audio so the summary can be made later.
                m.error = "Only the transcript was made. " + (result.online_error or "Gemini was unavailable.")
            m.save()
            if m.summary:
                m.audio_path.unlink(missing_ok=True)  # the summary and transcript are kept
        except Exception as exc:
            m.error = str(exc) or "Could not summarize this recording."
            try:
                m.save()
            except OSError:
                pass
        self.done.emit(m)


class DropZone(QFrame):
    """Card that accepts a dropped audio or video file."""

    file_dropped = Signal(str)

    def __init__(self, parent: QWidget | None = None, accepts=None) -> None:
        super().__init__(parent)
        self._accepts = accepts or filetranscribe.is_supported
        self.setAcceptDrops(True)
        self._restyle(False)

    def _restyle(self, active: bool) -> None:
        border = FOCUS if active else LINE
        bg = GLASS_HOVER if active else GLASS
        self.setStyleSheet(f"DropZone {{ background: {bg}; border: 1.5px dashed {border}; border-radius: 14px; }}")

    def _file_from(self, event: object) -> str | None:
        mime = event.mimeData()  # type: ignore[attr-defined]
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            if url.isLocalFile() and self._accepts(url.toLocalFile()):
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
    app_task_requested = Signal(str, str)  # app, task: run through the connected apps (with approval)
    app_calls_requested = Signal(str, object)  # app, ready composio.PlannedCall list: ask to approve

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
        self._meeting_rec: meetings.MeetingRecorder | None = None
        self._meeting_live: meetings.Meeting | None = None  # the one being recorded
        self._meeting_shown: meetings.Meeting | None = None
        self._meeting_workers: dict[str, MeetingSummaryWorker] = {}
        self._meeting_timer = QTimer(self)
        self._meeting_timer.setInterval(200)
        self._meeting_timer.timeout.connect(self._tick_meeting)
        # Live transcript: a chunk of the call every few seconds.
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(LIVE_CHUNK_MS)
        self._live_timer.timeout.connect(self._live_tick)
        self._live_job: QThread | None = None
        self._live_text = ""
        self._meeting_jobs: set = set()
        self.example_cards: dict[str, QWidget] = {}  # example cards by title (the tour points at some)
        self._call_app = ""  # set when the recording was started for a call PageFlow noticed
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
        QTimer.singleShot(0, self._check_whats_new)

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
        self.stack.addWidget(self._scroll_page(self._build_snippets()))
        self.stack.addWidget(self._scroll_page(self._build_commands()))
        self.stack.addWidget(self._scroll_page(self._build_ask()))
        self.stack.addWidget(self._scroll_page(self._build_apps()))
        self.stack.addWidget(self._scroll_page(self._build_transcribe()))
        self.stack.addWidget(self._scroll_page(self._build_meetings()))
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

    SNIPPETS_PAGE = 2  # sidebar and stack index of the Snippets page
    APPS_PAGE = 5  # sidebar and stack index of the Apps page
    HISTORY_PAGE = 8  # sidebar and stack index of the History page

    def _show_page(self, index: int) -> None:
        if self.stack.currentIndex() == index:
            return
        self.stack.setCurrentIndex(index)
        fade_in(self.stack.currentWidget(), duration=240)
        if index == 0:
            self._replay_home_animations()
        elif index == self.HISTORY_PAGE:
            self.search_input.setFocus()
        elif index == self.APPS_PAGE:
            self._show_recent_actions()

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
        self.quick_card = quick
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

    # ----- what's new: a guided tour after an update ---------------------------

    def _check_whats_new(self) -> None:
        """After an update, walk the user to each new feature (when the window is next open)."""
        seen = self.config.last_version
        just_updated = updater.UPDATED_FLAG in sys.argv  # the setup restarts PageFlow with this after an update
        if not seen and not just_updated:
            # First run: nothing to announce. Remember this version for next time.
            self._remember_version()
            return
        if seen and not updater.is_newer(__version__, seen):
            return
        steps = tour.steps_between(seen or "0", __version__)
        if not steps:
            self._remember_version()
            return
        self._pending_tour = steps
        if self.isVisible():
            QTimer.singleShot(700, self._start_pending_tour)

    def _start_pending_tour(self) -> None:
        steps, self._pending_tour = getattr(self, "_pending_tour", None), None
        if steps and self.isVisible() and getattr(self, "_tour", None) is None:
            self.start_tour(steps)

    def start_tour(self, steps: list | None = None) -> None:
        """Show the tour; with no steps given, the newest version's (the "What's new" button)."""
        if steps is None:
            newest = [s for s in tour.STEPS if not updater.is_newer(s.version, __version__)]
            latest = max((s.version for s in newest), key=updater.parse_version, default="")
            steps = [s for s in newest if s.version == latest]
        if not steps:
            self.toast.show_text("Nothing new to show yet")
            return
        colors = {"card": CARD, "line": LINE, "text": TEXT, "muted": MUTED, "accent": ACCENT, "dark": IS_DARK}
        self._tour = tour.TourOverlay(
            self, steps, self._tour_target, self.sidebar.select, colors,
            on_all_changes=lambda: QDesktopServices.openUrl(QUrl(updater.RELEASE_PAGE.format(version=__version__))),
        )
        self._tour.finished.connect(self._tour_finished)
        self._tour.start()

    def _tour_finished(self) -> None:
        self._tour = None
        self._remember_version()

    def _tour_target(self, step: "tour.Step") -> QWidget | None:
        kind, _, arg = step.target.partition(":")
        try:
            if kind == "row":
                return getattr(self, arg).parentWidget()
            if kind == "example":
                return self.example_cards.get(arg)
            if kind == "nav":
                return self.sidebar.buttons[int(arg)]
            return getattr(self, step.target)
        except (AttributeError, IndexError, ValueError):
            return None

    def _remember_version(self) -> None:
        """Save only the version seen, never the rest of the window's fields."""
        if self._loading:
            return
        self.config.last_version = __version__
        self.config.save()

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
        self.chk_learn = ToggleSwitch()
        self._add_setting_row(
            cleanup, "Learn from your fixes",
            "When you correct a name right after dictating, PageFlow spells it your way next time. Read on this PC only.",
            self.chk_learn,
        )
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
        for chk in (self.chk_fillers, self.chk_punct, self.chk_learn):
            chk.toggled.connect(self._schedule_save)
        self.vocab_input.textChanged.connect(self._schedule_save)
        lay.addSpacing(10)

        lay.addWidget(_label("STYLE PER APP", "Eyebrow"))
        lay.addWidget(_label(
            "PageFlow checks which app you are typing in and writes to suit it. Other apps keep the normal style.",
            "Muted", wrap=True,
        ))
        card = QFrame()
        _cls(card, "Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 18, 20, 18)
        self.app_style_list = AppStyleList()
        self.app_style_list.changed.connect(self._schedule_save)
        cv.addWidget(self.app_style_list)
        lay.addWidget(card)
        lay.addStretch()
        return page

    # ----- snippets ----------------------------------------------------------

    def _build_snippets(self) -> QWidget:
        page, lay = self._page(
            "Snippets",
            "Say a short phrase and PageFlow types the saved text: your address, links, sign-offs, replies you send often.",
        )
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 52, 0)
        head.setSpacing(10)
        head.addWidget(_label("WHEN YOU SAY", "Eyebrow"), 4)
        head.addSpacing(26)
        head.addWidget(_label("PAGEFLOW TYPES", "Eyebrow"), 6)
        lay.addLayout(head)
        card = QFrame()
        _cls(card, "Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 18, 20, 18)
        self.snippet_list = SnippetList()
        self.snippet_list.changed.connect(self._schedule_save)
        cv.addWidget(self.snippet_list)
        lay.addWidget(card)
        lay.addSpacing(10)
        lay.addWidget(_label("HOW TO USE", "Eyebrow"))
        lay.addLayout(self._example_grid(self.SNIPPET_EXAMPLES))
        lay.addStretch()
        return page

    SNIPPET_EXAMPLES = [
        ("Say it on its own", ["my address", "my email"]),
        ("Or ask for it", ["insert my address", "paste my zoom link"]),
        ("Use it anywhere", ["Hold the dictation shortcut, say the phrase, let go"]),
    ]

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
        "Message Asha on WhatsApp",
        "Email Rahul about the meeting",
        "Add lunch with Asha tomorrow at 1",
        "Remind me in 20 minutes to call mom",
        "Set a 5 minute timer",
        "Take a screenshot",
        "Snap this window to the left",
        "Turn the brightness down",
        "Open Bluetooth settings",
        "Open Notepad and write a poem",
    ]

    ASK_EXAMPLES = [
        ("Quick answers", ["What is the capital of Australia?", "How many grams in a pound?"]),
        ("Maths", ["What is 18% of 2,450?", "Split 3,600 between 4 people"]),
        ("About selected text", ["What does this mean?", "Is this email polite enough?"]),
        ("Your day", ["What's my day?", "Brief me"]),
        ("About your screen", ["What does this error mean?", "Summarize this page"]),
        ("Follow-ups", ["And how many people live there?", "Write that as a message to Priya"]),
        ("Show me how", ["Where is the export button?", "Walk me through adding a column"]),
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
        q.setStyleSheet(f"font-family: {UI_FONT}; font-size: 13px; color: {MUTED};")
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
            self.example_cards[title] = card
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
        self.command_combo.currentIndexChanged.connect(lambda _i: self._on_shortcut_picked(self.command_combo))
        self._add_setting_row(sc, "Command shortcut", "", self.command_combo)
        lay.addWidget(sc)
        lay.addSpacing(10)

        lay.addWidget(_label("TRY SAYING", "Eyebrow"))
        lay.addLayout(self._example_grid(self.COMMAND_EXAMPLES))
        lay.addStretch()
        return page

    def _on_shortcut_picked(self, combo: QComboBox) -> None:
        """Save a new shortcut, unless another feature already uses exactly the same keys."""
        if getattr(self, "_loading", False):
            return
        others = {
            "dictation": (getattr(self, "hotkey_combo", None), self.config.hotkey),
            "commands": (getattr(self, "command_combo", None), self.config.command_hotkey),
            "Ask": (getattr(self, "ask_combo", None), self.config.ask_hotkey),
        }
        picked = str(combo.currentData() or "")
        keys = set(picked.split("+")) if picked else set()
        for name, (other, saved) in others.items():
            if other is combo or other is None or not keys:
                continue
            current = str(other.currentData() or "")
            if current and set(current.split("+")) == keys:
                previous = next((v for n, (o, v) in others.items() if o is combo), "")
                combo.blockSignals(True)
                combo.setCurrentIndex(max(0, combo.findData(previous)))
                combo.blockSignals(False)
                self.toast.show_text(f"{' + '.join(_hotkey_parts(picked))} is already used for {name}")
                return
        self._schedule_save()

    def _build_memory_card(self) -> QFrame:
        """What PageFlow remembers about the user: a switch, the notes, and a way to add or remove them."""
        card = self._settings_card()
        self.chk_memory = ToggleSwitch()
        self.chk_memory.toggled.connect(self._schedule_save)
        self._add_setting_row(
            card, "Remember things about me",
            "PageFlow keeps short notes, like who Rahul is, and uses them when you ask. Kept on this PC and "
            "sent to your AI provider with your requests. Never passwords or card numbers.",
            self.chk_memory,
        )
        self.memory_card = card
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(20, 4, 20, 16)
        v.setSpacing(8)
        self.memory_rows = QVBoxLayout()
        self.memory_rows.setSpacing(6)
        v.addLayout(self.memory_rows)
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.memory_input = QLineEdit()
        self.memory_input.setPlaceholderText("Add something to remember, e.g. Rahul is my manager")
        self.memory_input.returnPressed.connect(self._add_memory)
        add_row.addWidget(self.memory_input, 1)
        add_btn = QPushButton("Add")
        _cls(add_btn, "Ghost")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.clicked.connect(self._add_memory)
        add_row.addWidget(add_btn)
        self.memory_clear_btn = QPushButton("Forget everything")
        _cls(self.memory_clear_btn, "Ghost")
        self.memory_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.memory_clear_btn.clicked.connect(self._clear_memory)
        add_row.addWidget(self.memory_clear_btn)
        v.addLayout(add_row)
        card.layout().addWidget(body)
        self.refresh_memory()
        return card

    def refresh_memory(self) -> None:
        """Redraw the remembered notes (after a command added or removed some)."""
        if not hasattr(self, "memory_rows"):
            return
        while self.memory_rows.count():
            item = self.memory_rows.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        facts = memory.load()
        if not facts:
            self.memory_rows.addWidget(_label(
                "Nothing yet. Say \u201cremember that Rahul is my manager\u201d, or add a note below.", "Faint", wrap=True))
        for fact in reversed(facts):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(10)
            text = _label(fact["text"], wrap=True)
            text.setStyleSheet("font-size: 13px;")
            h.addWidget(text, 1)
            if fact.get("source") == "auto":
                tag = _label("learned", "Faint")
                tag.setToolTip("PageFlow picked this up from one of your requests")
                h.addWidget(tag)
            remove = QPushButton()
            _cls(remove, "Icon")
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            remove.setIcon(svg_to_icon(TRASH_SVG, size=32, color=MUTED))
            remove.setIconSize(QSize(15, 15))
            remove.setToolTip("Forget this")
            remove.clicked.connect(lambda _c=False, t=fact["text"]: self._remove_memory(t))
            h.addWidget(remove)
            self.memory_rows.addWidget(row)
        self.memory_clear_btn.setVisible(bool(facts))

    def _add_memory(self) -> None:
        text = self.memory_input.text().strip()
        if not text:
            return
        stored = memory.add(text, "you")
        if stored:
            self.memory_input.clear()
            self.refresh_memory()
            self.toast.show_text("Remembered")
        else:
            self.toast.show_text("Not saved: no passwords or private numbers")

    def _remove_memory(self, text: str) -> None:
        memory.remove_exact(text)
        self.refresh_memory()
        self.toast.show_text("Forgotten")

    def _clear_memory(self) -> None:
        answer = QMessageBox.question(
            self, "Forget everything?",
            "PageFlow will forget everything it remembers about you. This cannot be undone.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            memory.clear()
            self.refresh_memory()
            self.toast.show_text("Forgotten")

    def _build_ask(self) -> QWidget:
        page, lay = self._page("Ask & Control", "Ask a question or tell your PC what to do.")

        lay.addWidget(_label("SHORTCUT", "Eyebrow"))
        sc = self._settings_card()
        self.ask_combo = QComboBox()
        self.ask_combo.setMinimumWidth(260)
        for preset in ASK_HOTKEY_PRESETS:
            self.ask_combo.addItem(" + ".join(_hotkey_parts(preset)) if preset else "Same as commands", preset)
        self.ask_combo.currentIndexChanged.connect(lambda _i: self._on_shortcut_picked(self.ask_combo))
        self._add_setting_row(sc, "Ask shortcut", "", self.ask_combo)
        lay.addWidget(sc)
        lay.addSpacing(10)

        lay.addWidget(_label("TRY ASKING", "Eyebrow"))
        lay.addLayout(self._example_grid(self.ASK_EXAMPLES))
        lay.addSpacing(10)

        lay.addWidget(_label("MEMORY", "Eyebrow"))
        lay.addWidget(self._build_memory_card())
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
        lay.addWidget(_label(
            "Messages, emails and events are only drafted: you send or save them. "
            "It never deletes files, pays or shuts down.", "Faint", wrap=True))
        lay.addSpacing(10)

        lay.addWidget(_label("MY ROUTINES", "Eyebrow"))
        rc = QFrame()
        _cls(rc, "Card")
        rv = QVBoxLayout(rc)
        rv.setContentsMargins(20, 16, 20, 16)
        rv.setSpacing(8)
        rv.setSpacing(12)
        rv.addWidget(_label(
            "Say any keyword to open its website or run its steps. Press Enter after each keyword.", "Faint", wrap=True))
        self.routines_list = RoutineList()
        self.routines_list.changed.connect(self._schedule_save)
        rv.addWidget(self.routines_list)
        lay.addWidget(rc)
        lay.addSpacing(10)

        lay.addWidget(_label("CONTACTS", "Eyebrow"))
        wc = QFrame()
        _cls(wc, "Card")
        wv = QVBoxLayout(wc)
        wv.setContentsMargins(20, 16, 20, 16)
        wv.setSpacing(12)
        wv.addWidget(_label("Numbers for WhatsApp messages, emails for email drafts. Say the name in a command.", "Faint", wrap=True))
        self.contacts_list = ContactList()
        self.contacts_list.changed.connect(self._schedule_save)
        wv.addWidget(self.contacts_list)
        lay.addWidget(wc)
        lay.addSpacing(6)
        apps_link = QPushButton("Use Gmail, Slack, Notion and more by voice: open Apps  \u2192")
        _cls(apps_link, "Ghost")
        apps_link.setCursor(Qt.CursorShape.PointingHandCursor)
        apps_link.clicked.connect(lambda: self.sidebar.select(self.APPS_PAGE))
        lay.addWidget(apps_link, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch()
        return page

    # ----- Apps page (Composio: the user's online apps) --------------------------

    def _build_apps(self) -> QWidget:
        page, lay = self._page(
            "Apps",
            "Use Gmail, Slack, Notion, Google Calendar and more by voice. Reading runs straight away; "
            "anything that sends, changes or deletes waits for you to press Approve.",
        )
        self._composio_jobs: set = set()
        self._composio_poll = QTimer(self)
        self._composio_poll.setInterval(5000)
        self._composio_poll.timeout.connect(self._poll_composio)
        self._composio_poll_left = 0
        self._composio_waiting_for = ""

        lay.addWidget(_label("COMPOSIO KEY", "Eyebrow"))
        kc = QFrame()
        _cls(kc, "Card")
        kv = QVBoxLayout(kc)
        kv.setContentsMargins(20, 16, 20, 16)
        kv.setSpacing(12)
        kv.addWidget(_label(
            "PageFlow reaches your apps through Composio. Paste your project API key (it starts with ak_). "
            "App sign-ins happen on the app's own page, so PageFlow never sees your passwords.", "Faint", wrap=True))
        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        self.composio_key_input = QLineEdit()
        self.composio_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.composio_key_input.setPlaceholderText("Composio API key")
        self.composio_key_input.setStyleSheet("QLineEdit { border-radius: 12px; padding: 9px 12px; }")
        self.composio_key_input.editingFinished.connect(self._on_composio_key)
        key_row.addWidget(self.composio_key_input, 1)
        get_key = QPushButton("Get a key")
        _cls(get_key, "Ghost")
        get_key.setCursor(Qt.CursorShape.PointingHandCursor)
        get_key.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(composio.KEY_URL)))
        key_row.addWidget(get_key)
        kv.addLayout(key_row)
        self.composio_status = _label("", "Faint", wrap=True)
        self.composio_status.hide()
        kv.addWidget(self.composio_status)
        lay.addWidget(kc)
        lay.addSpacing(10)

        head = QHBoxLayout()
        head.addWidget(_label("CONNECTED", "Eyebrow"))
        head.addStretch()
        refresh = QPushButton("Refresh")
        _cls(refresh, "Ghost")
        refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh.clicked.connect(self._refresh_composio_apps)
        head.addWidget(refresh)
        lay.addLayout(head)
        self.connected_box = QFrame()
        _cls(self.connected_box, "Card")
        self.connected_lay = QGridLayout(self.connected_box)
        self.connected_lay.setContentsMargins(20, 16, 20, 16)
        self.connected_lay.setHorizontalSpacing(12)
        self.connected_lay.setVerticalSpacing(12)
        lay.addWidget(self.connected_box)
        lay.addSpacing(10)

        lay.addWidget(_label("CONNECT AN APP", "Eyebrow"))
        lay.addWidget(_label(
            "Or skip this: give a command for any app and PageFlow offers to connect it.", "Faint", wrap=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        self.app_buttons: dict[str, QPushButton] = {}
        for i, (slug, _color, what) in enumerate(composio.POPULAR):
            card = QFrame()
            _cls(card, "Card")
            h = QHBoxLayout(card)
            h.setContentsMargins(14, 12, 14, 12)
            h.setSpacing(12)
            h.addWidget(self._app_badge(slug, 36))
            col = QVBoxLayout()
            col.setSpacing(2)
            name = _label(composio.display_name(slug))
            name.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {TEXT};")
            col.addWidget(name)
            col.addWidget(_label(what, "Faint", wrap=True))
            h.addLayout(col, 1)
            btn = QPushButton("Connect")
            _cls(btn, "Ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, s=slug: self._connect_composio_app(s))
            h.addWidget(btn)
            self.app_buttons[slug] = btn
            grid.addWidget(card, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        lay.addLayout(grid)
        lay.addSpacing(10)

        lay.addWidget(_label("TRY SAYING", "Eyebrow"))
        lay.addLayout(self._example_grid([
            ("Email", ["What are my latest emails?", "Reply to Rahul that Friday works"]),
            ("Calendar", ["Am I free tomorrow at 4?", "Add a call with Asha on Monday at 11"]),
            ("Work apps", ["Post in general on Slack that the build is fixed", "Make a Notion page called Ideas"]),
        ]))
        lay.addSpacing(10)

        lay.addWidget(_label("RECENT ACTIONS", "Eyebrow"))
        self.recent_box = QFrame()
        _cls(self.recent_box, "Card")
        self.recent_lay = QVBoxLayout(self.recent_box)
        self.recent_lay.setContentsMargins(20, 14, 20, 14)
        self.recent_lay.setSpacing(8)
        lay.addWidget(self.recent_box)
        lay.addStretch()
        return page

    def _app_badge(self, slug: str, size: int) -> QLabel:
        """The app's own logo on a white rounded tile (letter badge if no logo)."""
        badge = QLabel()
        badge.setFixedSize(size, size)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        data = composio.logo_bytes(slug)
        ratio = self.devicePixelRatioF() or 1.0
        pix = app_logo_pixmap(data, int(size * 0.64), ratio) if data else None
        if pix is not None:
            badge.setPixmap(pix)
            badge.setStyleSheet(
                f"background: #FFFFFF; border-radius: {size // 4}px;"
                + ("" if IS_DARK else f" border: 1px solid {LINE};")
            )
            return badge
        badge.setText(composio.display_name(slug)[:1].upper())
        color = composio.COLORS.get(composio.norm(slug), "#6B7280")
        badge.setStyleSheet(
            f"background: {color}; color: #FFFFFF; border-radius: {size // 4}px;"
            f"font-size: {int(size * 0.44)}px; font-weight: 700;"
        )
        return badge

    def _show_recent_actions(self) -> None:
        while self.recent_lay.count():
            item = self.recent_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        items = composio.recent_actions()[:8]
        if not items:
            self.recent_lay.addWidget(_label("Nothing yet. Actions PageFlow runs in your apps show up here.", "Faint"))
            return
        for it in items:
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            dot = QLabel()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background: {GOOD if it.get('ok') else DANGER}; border-radius: 4px;")
            row.addWidget(dot)
            row.addWidget(_label(str(it.get("summary", "")), wrap=True), 1)
            try:
                when = datetime.fromisoformat(str(it.get("time"))).strftime("%d %b, %H:%M")
            except ValueError:
                when = ""
            row.addWidget(_label(when, "Faint"))
            self.recent_lay.addWidget(holder)

    def _composio_note(self, text: str) -> None:
        self.composio_status.setText(text)
        self.composio_status.setVisible(bool(text))

    def _composio_ids(self) -> tuple[str, str]:
        if not self.config.composio_user_id:
            self.config.composio_user_id = composio.new_user_id()
            self._save_settings()
        return self.config.composio_api_key.strip(), self.config.composio_user_id

    def _run_bg(self, fn, done, failed=None) -> None:
        job = _BackgroundJob(fn)
        job.done.connect(done)
        job.failed.connect(failed or (lambda msg: self._composio_note(msg)))
        job.finished.connect(lambda j=job: (self._composio_jobs.discard(j), j.deleteLater()))
        self._composio_jobs.add(job)
        job.start()

    def _show_composio_apps(self) -> None:
        while self.connected_lay.count():
            item = self.connected_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        apps = [a for a in self.config.composio_apps.split(",") if a]
        if not apps:
            msg = ("No apps connected yet." if self.config.composio_api_key.strip()
                   else "Add your Composio key above to start.")
            self.connected_lay.addWidget(_label(msg, "Faint"), 0, 0)
        for i, app in enumerate(apps):
            tile = QWidget()
            h = QHBoxLayout(tile)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(10)
            h.addWidget(self._app_badge(app, 30))
            col = QVBoxLayout()
            col.setSpacing(0)
            name = _label(composio.display_name(app))
            name.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {TEXT};")
            col.addWidget(name)
            ok = _label("Connected")
            ok.setStyleSheet(f"font-size: 12px; color: {GOOD};")
            col.addWidget(ok)
            h.addLayout(col)
            h.addStretch()
            self.connected_lay.addWidget(tile, i // 4, i % 4)
        for c in range(4):
            self.connected_lay.setColumnStretch(c, 1)
        connected = {composio.norm(a) for a in apps}
        for slug, btn in self.app_buttons.items():
            on = slug in connected
            btn.setText("Connected" if on else "Connect")
            btn.setEnabled(not on)

    def refresh_composio_chips(self) -> None:
        self._show_composio_apps()
        self._show_recent_actions()

    def _on_composio_key(self) -> None:
        key = self.composio_key_input.text().strip()
        if key == self.config.composio_api_key:
            return
        self.config.composio_api_key = key
        if not key:
            self.config.composio_apps = ""
            self._show_composio_apps()
        self._save_settings()
        if key:
            self._refresh_composio_apps()

    def _refresh_composio_apps(self) -> None:
        key, uid = self._composio_ids()
        if not key:
            self._composio_note("Paste your Composio API key first.")
            return
        if not self._composio_waiting_for:
            self._composio_note("Checking your apps...")

        def done(apps: object) -> None:
            self.config.composio_apps = ",".join(apps) if isinstance(apps, list) else ""
            self._save_settings()
            self._show_composio_apps()
            missing = [a for a in (apps or []) if composio.logo_bytes(a) is None]
            if missing:
                self._run_bg(lambda: composio.fetch_logos(missing),
                             lambda added: added and self._show_composio_apps(), lambda _msg: None)
            waiting = self._composio_waiting_for
            if waiting and waiting in (apps or []):
                self._composio_poll.stop()
                self._composio_waiting_for = ""
                self._composio_note(f"{composio.display_name(waiting)} is connected. Try one of the commands below.")
            elif not waiting:
                self._composio_note("")

        self._run_bg(lambda: composio.connected_apps(key, uid), done)

    def _connect_composio_app(self, app: str) -> None:
        key, uid = self._composio_ids()
        if not key:
            self._composio_note("Paste your Composio API key first.")
            return
        name = composio.display_name(app)
        self._composio_note(f"Opening the sign-in page for {name}...")

        def done(url: object) -> None:
            QDesktopServices.openUrl(QUrl(str(url)))
            self._composio_note(f"Finish signing in to {name} in your browser. PageFlow checks every few seconds.")
            self._composio_waiting_for = app
            self._composio_poll_left = 36  # about 3 minutes
            self._composio_poll.start()

        self._run_bg(lambda: composio.connect_link(key, uid, app), done)

    def _poll_composio(self) -> None:
        self._composio_poll_left -= 1
        if self._composio_poll_left <= 0:
            self._composio_poll.stop()
            self._composio_note(
                f"{composio.display_name(self._composio_waiting_for)} is not connected yet. "
                "Press Refresh after you finish signing in.")
            self._composio_waiting_for = ""
            return
        self._refresh_composio_apps()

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

    # ----- summarize a call ------------------------------------------------

    def _build_meetings(self) -> QWidget:
        page, lay = self._page("Summarize", "Record a call or meeting, or use a file, and get the key points.")

        rec = QFrame()
        _cls(rec, "Card")
        rec.setObjectName("RecCard")
        self.meeting_card = rec
        rh = QHBoxLayout(rec)
        rh.setContentsMargins(24, 20, 24, 20)
        rh.setSpacing(18)
        self.meeting_btn = QPushButton("Start recording")
        _cls(self.meeting_btn, "Primary")
        self.meeting_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_btn.setMinimumWidth(190)
        self.meeting_btn.clicked.connect(self._toggle_meeting)
        rh.addWidget(self.meeting_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        info = QVBoxLayout()
        info.setSpacing(6)
        time_row = QHBoxLayout()
        time_row.setSpacing(10)
        self.meeting_time = _label("0:00")
        self.meeting_time.setStyleSheet("font-size: 26px; font-weight: 600;")
        time_row.addWidget(self.meeting_time)
        # Red dot and REC badge, shown only while recording; the dot blinks.
        self.meeting_rec_badge = QWidget()
        bh = QHBoxLayout(self.meeting_rec_badge)
        bh.setContentsMargins(10, 3, 10, 3)
        bh.setSpacing(6)
        self.meeting_rec_dot = QFrame()
        self.meeting_rec_dot.setFixedSize(10, 10)
        bh.addWidget(self.meeting_rec_dot)
        rec_lbl = _label("REC")
        rec_lbl.setStyleSheet(f"color: {DANGER}; font-size: 12px; font-weight: 700; letter-spacing: 1px;")
        bh.addWidget(rec_lbl)
        self.meeting_rec_badge.setObjectName("RecBadge")
        self.meeting_rec_badge.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.meeting_rec_badge.setStyleSheet(
            f"QWidget#RecBadge {{ border: 1px solid {DANGER}; border-radius: 11px; }}"
        )
        self.meeting_rec_badge.hide()
        time_row.addWidget(self.meeting_rec_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        time_row.addStretch()
        info.addLayout(time_row)
        self.meeting_meter = QFrame()
        self.meeting_meter.setFixedHeight(6)
        self.meeting_meter.setStyleSheet(f"background: {LINE}; border-radius: 3px;")
        self.meeting_meter_fill = QFrame(self.meeting_meter)
        self.meeting_meter_fill.setStyleSheet(f"background: {ACCENT}; border-radius: 3px;")
        self.meeting_meter_fill.setGeometry(0, 0, 0, 6)
        info.addWidget(self.meeting_meter)
        self.meeting_status = _label("", "Muted", wrap=True)
        info.addWidget(self.meeting_status)
        rh.addLayout(info, 1)
        lay.addWidget(rec)
        lay.addWidget(self._build_live_card())

        src = self._settings_card()
        self.chk_meeting_mic = ToggleSwitch()
        self.chk_meeting_mic.toggled.connect(self._schedule_save)
        self.chk_meeting_mic.toggled.connect(self._update_meeting_controls)
        self._add_setting_row(src, "Your microphone", "", self.chk_meeting_mic)
        self.chk_meeting_speakers = ToggleSwitch()
        self.chk_meeting_speakers.toggled.connect(self._schedule_save)
        self.chk_meeting_speakers.toggled.connect(self._update_meeting_controls)
        self._add_setting_row(src, "Call audio", "What you hear: Zoom, Meet, Teams, WhatsApp calls.", self.chk_meeting_speakers)
        self.meeting_speaker_combo = QComboBox()
        self.meeting_speaker_combo.setMinimumWidth(260)
        self.meeting_speaker_combo.addItem("Windows default", "")
        for name in meetings.list_speakers():
            self.meeting_speaker_combo.addItem(name, name)
        self.meeting_speaker_combo.currentIndexChanged.connect(self._schedule_save)
        self._add_setting_row(src, "Call audio from", "Pick the speaker or headset your call plays on.", self.meeting_speaker_combo)
        self.meeting_people = QLineEdit()
        self.meeting_people.setPlaceholderText("Names, separated by commas")
        self.meeting_people.setMinimumWidth(260)
        self._add_setting_row(src, "People on the call", "Optional. Helps label who said what.", self.meeting_people)
        self.chk_detect_calls = ToggleSwitch()
        self.chk_detect_calls.toggled.connect(self._schedule_save)
        self._add_setting_row(
            src, "Offer notes when a call starts", "Zoom, Teams, Meet, WhatsApp, Slack and more.", self.chk_detect_calls
        )
        lay.addWidget(src)
        lay.addWidget(_label("Tell others before you record a call.", "Faint"))
        lay.addSpacing(6)

        lay.addWidget(_label("OR SUMMARIZE A FILE", "Eyebrow"))
        drop = DropZone(accepts=filetranscribe.can_summarize)
        drop.file_dropped.connect(self._summarize_file)
        dh = QHBoxLayout(drop)
        dh.setContentsMargins(24, 18, 24, 18)
        dh.setSpacing(16)
        dtext = QVBoxLayout()
        dtext.setSpacing(3)
        head = _label("Drop a recording, transcript or document here")
        head.setStyleSheet("font-size: 14px; font-weight: 600;")
        dtext.addWidget(head)
        dtext.addWidget(_label("Audio, video, PDF, Word, TXT, SRT, VTT, Markdown, HTML", "Faint", wrap=True))
        dh.addLayout(dtext, 1)
        choose = QPushButton("Choose file")
        _cls(choose, "Ghost")
        choose.setCursor(Qt.CursorShape.PointingHandCursor)
        choose.clicked.connect(self._choose_summary_file)
        dh.addWidget(choose, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(drop)
        lay.addSpacing(6)

        # Result of the selected meeting.
        self.meeting_result = QWidget()
        rv = QVBoxLayout(self.meeting_result)
        rv.setContentsMargins(0, 4, 0, 0)
        rv.setSpacing(12)
        head = QHBoxLayout()
        self.meeting_title = _label("", "CardTitle", wrap=True)
        head.addWidget(self.meeting_title, 1)
        close = QPushButton("Close")
        _cls(close, "Soft")
        close.setIcon(svg_to_icon(CLOSE_SVG, size=32, color=MUTED))
        close.setIconSize(QSize(12, 12))
        close.setToolTip("Close this summary")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self._close_meeting)
        head.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        rv.addLayout(head)
        self.meeting_meta = _label("", "Faint")
        rv.addWidget(self.meeting_meta)
        card = QFrame()
        _cls(card, "Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(22, 18, 22, 18)
        self.meeting_summary = QTextBrowser()
        self.meeting_summary.setOpenLinks(False)
        self.meeting_summary.setFrameShape(QFrame.Shape.NoFrame)
        self.meeting_summary.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.meeting_summary.setStyleSheet(f"QTextBrowser {{ background: transparent; color: {TEXT}; font-size: 14px; }}")
        self.meeting_summary.document().setDocumentMargin(0)
        self.meeting_summary.document().documentLayout().documentSizeChanged.connect(
            lambda size: self.meeting_summary.setFixedHeight(int(size.height()) + 6)
        )
        cv.addWidget(self.meeting_summary)
        self.meeting_retry = QPushButton("Try again")
        _cls(self.meeting_retry, "Primary")
        self.meeting_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_retry.clicked.connect(lambda: self._summarize_meeting(self._meeting_shown))
        cv.addWidget(self.meeting_retry, 0, Qt.AlignmentFlag.AlignLeft)
        rv.addWidget(card)

        self.meeting_names_row = QWidget()
        nr = QHBoxLayout(self.meeting_names_row)
        nr.setContentsMargins(0, 0, 0, 0)
        nr.setSpacing(10)
        self.meeting_names = QLineEdit()
        self.meeting_names.setPlaceholderText("People on the call, e.g. Asha, Rahul, Neha")
        self.meeting_names.returnPressed.connect(self._relabel_meeting)
        nr.addWidget(self.meeting_names, 1)
        self.meeting_names_btn = QPushButton("Update names")
        _cls(self.meeting_names_btn, "Ghost")
        self.meeting_names_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_names_btn.clicked.connect(self._relabel_meeting)
        nr.addWidget(self.meeting_names_btn)
        rv.addWidget(self.meeting_names_row)

        self.meeting_transcript = QPlainTextEdit()
        self.meeting_transcript.setReadOnly(True)
        self.meeting_transcript.setMinimumHeight(320)
        self.meeting_transcript.setStyleSheet(
            f"QPlainTextEdit {{ background: {GLASS}; border: 1px solid {LINE}; border-radius: 14px; padding: 14px; }}"
        )
        self.meeting_transcript.hide()

        buttons = QHBoxLayout()
        self.meeting_tr_btn = QPushButton("Show transcript")
        self.meeting_tr_btn.clicked.connect(self._toggle_meeting_transcript)
        delete_btn = QPushButton("Delete")
        delete_btn.clicked.connect(self._delete_meeting)
        copy_btn = QPushButton("Copy summary")
        copy_btn.clicked.connect(
            lambda: self._copy_text(meetings.plain_summary(self._meeting_shown.summary) if self._meeting_shown else "")
        )
        save_btn = QPushButton("Save as text file")
        save_btn.clicked.connect(self._save_meeting)
        _cls(save_btn, "Primary")
        for b in (self.meeting_tr_btn, delete_btn, copy_btn):
            _cls(b, "Ghost")
        self.meeting_send_btn = QPushButton("Send notes")
        _cls(self.meeting_send_btn, "Ghost")
        send_menu = QMenu(self.meeting_send_btn)
        send_menu.addAction("Email to people on the call", lambda: self._send_meeting("email"))
        send_menu.addAction("Save to Notion", lambda: self._send_meeting("notion"))
        send_menu.addAction("Save to Google Docs", lambda: self._send_meeting("googledocs"))
        self.meeting_send_btn.setMenu(send_menu)
        self.meeting_send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_tasks_btn = QPushButton("Add tasks")
        _cls(self.meeting_tasks_btn, "Ghost")
        self.meeting_tasks_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_tasks_btn.setToolTip("Turn the action items into reminders or to-dos")
        self.meeting_tasks_btn.clicked.connect(self._meeting_tasks)
        buttons.addWidget(self.meeting_tr_btn)
        buttons.addWidget(delete_btn)
        buttons.addStretch()
        buttons.addWidget(self.meeting_tasks_btn)
        buttons.addWidget(self.meeting_send_btn)
        self.meeting_copy_btn, self.meeting_save_btn = copy_btn, save_btn
        for b in (self.meeting_tr_btn, delete_btn, copy_btn, save_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        buttons.addWidget(copy_btn)
        buttons.addWidget(save_btn)
        rv.addLayout(buttons)
        rv.addWidget(self.meeting_transcript)
        self.meeting_result.hide()
        lay.addWidget(self.meeting_result)

        lay.addWidget(self._build_ask_meetings())
        lay.addSpacing(6)
        self.meeting_recent_label = _label("RECENT", "Eyebrow")
        lay.addWidget(self.meeting_recent_label)
        self.meeting_list = QVBoxLayout()
        self.meeting_list.setSpacing(8)
        lay.addLayout(self.meeting_list)
        lay.addStretch()

        # Restore state after a theme switch (which rebuilds the UI).
        self._refresh_meeting_list()
        if self._meeting_shown is not None:
            self._show_meeting(self._meeting_shown)
        self._update_meeting_controls()
        return page

    def _toggle_meeting(self) -> None:
        if self._meeting_rec is not None:
            self._stop_meeting()
        else:
            self._start_meeting()

    def _mic_name(self) -> str | None:
        if self.config.mic_device_index is None:
            return None
        try:
            import sounddevice as sd

            return str(sd.query_devices(self.config.mic_device_index)["name"])
        except Exception:
            return None

    def _start_meeting(self) -> None:
        meeting = meetings.new_meeting()
        recorder = meetings.MeetingRecorder(
            meeting.audio_path,
            mic_name=self._mic_name(),
            use_mic=self.chk_meeting_mic.isChecked(),
            use_speakers=self.chk_meeting_speakers.isChecked(),
            speaker_name=self.meeting_speaker_combo.currentData() or None,
        )
        meeting.participants = self.meeting_people.text().strip()
        try:
            recorder.start()
        except meetings.RecorderError as exc:
            self.toast.show_text(str(exc))
            return
        meeting.sources = recorder.sources
        try:
            meeting.save()
        except OSError:
            pass
        self._fill_from_calendar(meeting)
        self._meeting_rec, self._meeting_live = recorder, meeting
        meeting.app = getattr(self, "_call_app", "")
        self._meeting_timer.start()
        self._live_text = ""
        self.live_transcript.clear()
        self.live_notes.clear()
        self.live_answer.hide()
        self.live_transcript.setPlaceholderText("Listening... the first lines appear in a few seconds.")
        self._live_timer.start()
        self._update_meeting_controls()

    def _stop_meeting(self, summarize: bool = True) -> None:
        recorder, meeting = self._meeting_rec, self._meeting_live
        if recorder is None or meeting is None:
            return
        self._meeting_timer.stop()
        self._live_timer.stop()
        self._meeting_rec = self._meeting_live = None
        meeting.notes = self.live_notes.toPlainText().strip()
        self._call_app = ""
        meeting.duration_sec = recorder.stop()
        meeting.timeline = recorder.timeline()
        self.meeting_people.clear()
        if recorder.error:
            meeting.error = recorder.error
        if meeting.duration_sec < 2:
            meeting.delete()
            if summarize:
                self.toast.show_text("Recording too short")
            self._update_meeting_controls()
            return
        meeting.save()
        if summarize:
            self._summarize_meeting(meeting)
        self._update_meeting_controls()
        self._refresh_meeting_list()

    # ----- live transcript, notes and catch-up while recording ---------------------

    def _build_live_card(self) -> QWidget:
        card = QFrame()
        _cls(card, "Card")
        self.live_card = card
        v = QVBoxLayout(card)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        cols = QHBoxLayout()
        cols.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(6)
        left.addWidget(_label("LIVE TRANSCRIPT", "Eyebrow"))
        self.live_transcript = QPlainTextEdit()
        self.live_transcript.setReadOnly(True)
        self.live_transcript.setMinimumHeight(200)
        self.live_transcript.setPlainText(getattr(self, "_live_text", ""))  # kept across a theme switch
        left.addWidget(self.live_transcript)
        cols.addLayout(left, 3)
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(_label("YOUR NOTES", "Eyebrow"))
        self.live_notes = QPlainTextEdit()
        self.live_notes.setPlaceholderText("Type anything worth remembering. The summary will cover it.")
        self.live_notes.setMinimumHeight(200)
        right.addWidget(self.live_notes)
        cols.addLayout(right, 2)
        v.addLayout(cols)
        row = QHBoxLayout()
        self.live_miss_btn = QPushButton("What did I miss?")
        _cls(self.live_miss_btn, "Ghost")
        self.live_miss_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_miss_btn.clicked.connect(self._what_did_i_miss)
        row.addWidget(self.live_miss_btn)
        row.addStretch()
        self.live_engine = _label("", "Faint")
        row.addWidget(self.live_engine)
        v.addLayout(row)
        self.live_answer = QLabel()
        self.live_answer.setWordWrap(True)
        self.live_answer.setTextFormat(Qt.TextFormat.MarkdownText)
        self.live_answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.live_answer.hide()
        v.addWidget(self.live_answer)
        card.hide()
        return card

    def _live_tick(self) -> None:
        rec = self._meeting_rec
        if rec is None or (self._live_job is not None and self._live_job.isRunning()):
            return  # the audio keeps collecting until the last chunk is done
        samples = rec.take_live_audio()
        if len(samples) == 0 or speech_seconds(samples) < 1.0:
            return
        config = self.config
        # Online first: the offline model is slower than real time on most laptops,
        # so it is only used when there is no API key.
        use_offline = not config.active_api_key() and offline.is_available(config)
        if not use_offline and not config.active_api_key():
            self.live_engine.setText("Live transcript needs an API key or the offline model")
            return
        self.live_engine.setText("On this PC" if use_offline else f"Using {providers.get(config.provider).name}")

        def run() -> str:
            if use_offline:
                return offline.transcribe_samples(samples, config)[0]
            return transcribe_audio(meetings.samples_to_wav(samples), config).text

        job = _BackgroundJob(run)
        job.done.connect(self._on_live_text)
        job.failed.connect(lambda msg: self.live_engine.setText("Live transcript paused: " + msg[:80]))
        job.finished.connect(lambda j=job: (self._meeting_jobs.discard(j), j.deleteLater()))
        self._meeting_jobs.add(job)
        self._live_job = job
        job.start()

    def _on_live_text(self, text: object) -> None:
        piece = " ".join(str(text or "").split())
        if not piece or self._meeting_rec is None:
            return
        self._live_text = (self._live_text + "\n\n" + piece).strip()
        bar = self.live_transcript.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.live_transcript.setPlainText(self._live_text)
        if at_end:
            bar.setValue(bar.maximum())

    def _what_did_i_miss(self) -> None:
        heard = self._live_text.strip()
        if not heard:
            self.live_answer.setText("Nothing has been transcribed yet. Try again in a few seconds.")
            self.live_answer.show()
            return
        notes = self.live_notes.toPlainText().strip()
        prompt = (
            "You help someone who is in a call right now and lost track. From the live transcript so far, give a "
            "short catch-up: what is being discussed now, anything decided, and anything asked of the user. "
            "At most 5 short bullet points. Use only the transcript."
        )
        user = f"Live transcript so far:\n{heard[-20000:]}" + (f"\n\nMy notes:\n{notes}" if notes else "")
        self.live_miss_btn.setEnabled(False)
        self.live_answer.setText("Catching you up...")
        self.live_answer.show()
        config = self.config

        def done(text: object) -> None:
            self.live_miss_btn.setEnabled(True)
            self.live_answer.setText(str(text).strip())

        def failed(msg: str) -> None:
            self.live_miss_btn.setEnabled(True)
            self.live_answer.setText(msg)

        job = _BackgroundJob(lambda: ask_model(config, prompt, user))
        job.done.connect(done)
        job.failed.connect(failed)
        job.finished.connect(lambda j=job: (self._meeting_jobs.discard(j), j.deleteLater()))
        self._meeting_jobs.add(job)
        job.start()

    # ----- questions across past meetings ---------------------------------------

    def _build_ask_meetings(self) -> QWidget:
        box = QWidget()
        outer = QVBoxLayout(box)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        outer.addWidget(_label("ASK YOUR MEETINGS", "Eyebrow"))
        card = QFrame()
        _cls(card, "Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.ask_meetings_input = QLineEdit()
        self.ask_meetings_input.setPlaceholderText("What did we decide about pricing? What do I owe Rahul?")
        self.ask_meetings_input.setStyleSheet("QLineEdit { border-radius: 12px; padding: 9px 12px; }")
        self.ask_meetings_input.returnPressed.connect(self._ask_meetings)
        row.addWidget(self.ask_meetings_input, 1)
        self.ask_meetings_btn = QPushButton("Ask")
        _cls(self.ask_meetings_btn, "Primary")
        self.ask_meetings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ask_meetings_btn.clicked.connect(self._ask_meetings)
        row.addWidget(self.ask_meetings_btn)
        v.addLayout(row)
        self.ask_meetings_answer = QLabel()
        self.ask_meetings_answer.setWordWrap(True)
        self.ask_meetings_answer.setTextFormat(Qt.TextFormat.MarkdownText)
        self.ask_meetings_answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ask_meetings_answer.hide()
        v.addWidget(self.ask_meetings_answer)
        self.ask_meetings_sources = QHBoxLayout()
        self.ask_meetings_sources.setSpacing(8)
        v.addLayout(self.ask_meetings_sources)
        outer.addWidget(card)
        return box

    def _ask_meetings(self) -> None:
        question = self.ask_meetings_input.text().strip()
        if not question:
            return
        limit = 400_000 if self.config.provider == "gemini" else 90_000
        text, used = meetings.corpus(meetings.load_meetings(limit=200), limit)
        while self.ask_meetings_sources.count():
            item = self.ask_meetings_sources.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not used:
            self.ask_meetings_answer.setText("No summarized meetings yet. Record or drop one first.")
            self.ask_meetings_answer.show()
            return
        from datetime import datetime as _dt

        prompt = (
            "Answer the user's question using only their past meetings below. Each meeting starts with a number "
            "in brackets. Be brief and specific (names, dates, numbers). Mention which meeting each point comes "
            "from by its title and date. If the meetings do not say, reply that you could not find it. "
            f"Today is {_dt.now():%A %d %B %Y}. On the very last line write SOURCES: and the numbers of the "
            "meetings you used, like SOURCES: 2, 5"
        )
        self.ask_meetings_btn.setEnabled(False)
        self.ask_meetings_answer.setText("Looking through your meetings...")
        self.ask_meetings_answer.show()
        config = self.config

        def done(raw: object) -> None:
            self.ask_meetings_btn.setEnabled(True)
            answer, nums = meetings.split_sources(str(raw))
            self.ask_meetings_answer.setText(answer or "No answer.")
            for n in nums:
                if 1 <= n <= len(used):
                    m = used[n - 1]
                    b = QPushButton(m.display_title()[:48])
                    _cls(b, "Ghost")
                    b.setCursor(Qt.CursorShape.PointingHandCursor)
                    b.setToolTip("Open this meeting")
                    b.clicked.connect(lambda _=False, mm=m: self._show_meeting(mm))
                    self.ask_meetings_sources.addWidget(b)
            self.ask_meetings_sources.addStretch()

        def failed(msg: str) -> None:
            self.ask_meetings_btn.setEnabled(True)
            self.ask_meetings_answer.setText(msg)

        job = _BackgroundJob(lambda: ask_model(config, prompt, f"Question: {question}\n\nMeetings:\n\n{text}", 120.0))
        job.done.connect(done)
        job.failed.connect(failed)
        job.finished.connect(lambda j=job: (self._meeting_jobs.discard(j), j.deleteLater()))
        self._meeting_jobs.add(job)
        job.start()

    # ----- call detection (driven by the app) -------------------------------------

    @property
    def meeting_recording(self) -> bool:
        return self._meeting_rec is not None

    def start_call_notes(self, app_name: str) -> bool:
        """Start recording a call PageFlow noticed. Returns False if it could not start."""
        if self._meeting_rec is not None:
            return True
        self._call_app = app_name
        self._start_meeting()
        return self._meeting_rec is not None

    def stop_call_notes(self) -> None:
        if self._meeting_rec is not None:
            self._stop_meeting()

    def shutdown(self) -> None:
        """App is quitting: keep what was recorded so it can be summarized later."""
        if self._meeting_rec is not None:
            self._stop_meeting(summarize=False)

    def _tick_meeting(self) -> None:
        rec = self._meeting_rec
        if rec is None:
            return
        secs = int(rec.elapsed)
        h, rem = divmod(secs, 3600)
        self.meeting_time.setText(f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}")
        on = int(rec.elapsed * 2) % 2 == 0  # blink twice a second
        self.meeting_rec_dot.setStyleSheet(f"background: {DANGER if on else 'transparent'}; border-radius: 5px;")
        width = self.meeting_meter.width()
        self.meeting_meter_fill.setGeometry(0, 0, int(width * rec.level), 6)
        if not rec.running:  # stopped by itself: error or the 4 hour limit
            if rec.error:
                self.toast.show_text(rec.error)
            self._stop_meeting()

    def _update_meeting_controls(self) -> None:
        recording = self._meeting_rec is not None
        self.meeting_btn.setText("Stop and summarize" if recording else "Start recording")
        _cls(self.meeting_btn, "Danger" if recording else "Primary")
        self.meeting_btn.style().unpolish(self.meeting_btn)
        self.meeting_btn.style().polish(self.meeting_btn)
        self.meeting_rec_badge.setVisible(recording)
        self.live_card.setVisible(recording)
        self.meeting_card.setStyleSheet(f"QFrame#RecCard {{ border: 1px solid {DANGER}; }}" if recording else "")
        self.meeting_meter_fill.setStyleSheet(f"background: {DANGER if recording else ACCENT}; border-radius: 3px;")
        if recording:
            self.meeting_rec_dot.setStyleSheet(f"background: {DANGER}; border-radius: 5px;")
        has_source = self.chk_meeting_mic.isChecked() or self.chk_meeting_speakers.isChecked()
        self.meeting_btn.setEnabled(recording or has_source)
        self.meeting_btn.setToolTip("" if recording or has_source else "Turn on your microphone or call audio")
        self.chk_meeting_mic.setEnabled(not recording)
        self.chk_meeting_speakers.setEnabled(not recording)
        self.meeting_speaker_combo.setEnabled(not recording and self.chk_meeting_speakers.isChecked())
        if recording:
            names = {"mic": "your microphone", "speakers": "call audio"}
            heard = " and ".join(names[s] for s in self._meeting_rec.sources)
            self.meeting_status.setText(f"Recording {heard}. Click Stop when the call ends.")
        else:
            self.meeting_time.setText("0:00")
            self.meeting_meter_fill.setGeometry(0, 0, 0, 6)
            busy = len(self._meeting_workers)
            self.meeting_status.setText("Summarizing..." if busy else "")
        self.meeting_status.setVisible(bool(self.meeting_status.text()))

    def _summarize_meeting(self, meeting: meetings.Meeting | None) -> None:
        if meeting is None or meeting.id in self._meeting_workers:
            return
        if not meeting.input_path.exists():
            self.toast.show_text("The file is no longer there")
            return
        meeting.error = ""
        worker = MeetingSummaryWorker(meeting, self.config)
        worker.progress.connect(self._on_meeting_progress)
        worker.done.connect(self._on_meeting_done)
        worker.finished.connect(worker.deleteLater)
        self._meeting_workers[meeting.id] = worker
        worker.start()
        self._show_meeting(meeting)
        self._update_meeting_controls()

    def _close_meeting(self) -> None:
        self._meeting_shown = None
        self.meeting_result.hide()
        self._refresh_meeting_list()

    def _relabel_meeting(self) -> None:
        m = self._meeting_shown
        if m is None or m.id in self._meeting_workers or not m.transcript.strip():
            return
        names = self.meeting_names.text().strip()
        if not names:
            self.toast.show_text("Type the names of the people on the call")
            return
        m.participants = names
        worker = MeetingSummaryWorker(m, self.config, relabel=True)
        worker.progress.connect(self._on_meeting_progress)
        worker.done.connect(self._on_meeting_done)
        worker.finished.connect(worker.deleteLater)
        self._meeting_workers[m.id] = worker
        worker.start()
        self._show_meeting(m)
        self._update_meeting_controls()

    def _choose_summary_file(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(filetranscribe.SUMMARY_EXTS))
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a file to summarize", str(Path.home()), f"Recordings and documents ({exts});;All files (*.*)"
        )
        if path:
            self._summarize_file(path)

    def _summarize_file(self, path: str) -> None:
        if not filetranscribe.can_summarize(path):
            self.toast.show_text("That file type is not supported")
            return
        meeting = meetings.new_meeting()
        meeting.source_path, meeting.source_name = str(Path(path).resolve()), Path(path).name
        meeting.participants = self.meeting_people.text().strip()
        try:
            meeting.save()
        except OSError:
            pass
        self._summarize_meeting(meeting)
        self._refresh_meeting_list()

    def _on_meeting_progress(self, meeting_id: str, message: str) -> None:
        if self._meeting_shown is not None and self._meeting_shown.id == meeting_id and not self._meeting_shown.done:
            self.meeting_summary.setMarkdown(f"*{message}*")

    def _on_meeting_done(self, meeting: object) -> None:
        assert isinstance(meeting, meetings.Meeting)
        self._meeting_workers.pop(meeting.id, None)
        self._update_meeting_controls()
        self._refresh_meeting_list()
        if self._meeting_shown is None or self._meeting_shown.id == meeting.id:
            self._show_meeting(meeting)
        worker = self.sender()
        relabel_error = getattr(worker, "relabel_error", "")
        if getattr(worker, "relabel", False):
            self.toast.show_text(relabel_error or "Names updated")
        else:
            self.toast.show_text("Summary ready" if meeting.summary else "No summary yet")

    def _show_meeting(self, meeting: meetings.Meeting) -> None:
        self._meeting_shown = meeting
        when = datetime.fromtimestamp(meeting.started).strftime("%d %b %Y, %I:%M %p")
        minutes, seconds = divmod(int(round(meeting.duration_sec)), 60)
        self.meeting_title.setText(meeting.display_title())
        meta = [when]
        if meeting.source_name:
            meta.append(meeting.source_name)
        if meeting.duration_sec:
            meta.append(f"{minutes}:{seconds:02d}")
        self.meeting_meta.setText("  \u00b7  ".join(meta))
        working = meeting.id in self._meeting_workers
        if working:
            self.meeting_summary.setMarkdown("*Updating names...*" if meeting.summary else "*Summarizing...*")
        elif meeting.summary:
            self.meeting_summary.setMarkdown(meetings.summary_markdown(meeting.summary))
        else:
            self.meeting_summary.setMarkdown(f"*{meeting.error or 'Not summarized yet.'}*")
        self.meeting_retry.setVisible(not meeting.summary and not working and meeting.input_path.exists())
        self.meeting_transcript.setPlainText(meeting.transcript)
        self.meeting_tr_btn.setVisible(bool(meeting.transcript))
        self.meeting_transcript.setVisible(False)
        self.meeting_tr_btn.setText("Show transcript")
        self.meeting_copy_btn.setVisible(bool(meeting.summary))
        self.meeting_send_btn.setVisible(bool(meeting.summary))
        self.meeting_tasks_btn.setVisible(bool(meeting.summary))
        self.meeting_tasks_btn.setEnabled(True)
        self.meeting_tasks_btn.setText("Add tasks")
        self.meeting_save_btn.setVisible(meeting.done)
        # Names can be added after a call: only for recordings and audio with several speakers.
        multi = len(set(meetings.transcript_labels(meeting.transcript))) >= 2
        self.meeting_names_row.setVisible(bool(meeting.summary) and multi and not working)
        self.meeting_names.setText(meeting.participants)
        self.meeting_result.show()
        self._refresh_meeting_list()

    def _fill_from_calendar(self, meeting: meetings.Meeting) -> None:
        """Name the meeting and its people from Google Calendar, when it is connected."""
        cfg = self.config
        key, uid = cfg.composio_api_key.strip(), cfg.composio_user_id.strip()
        apps = {composio.norm(a) for a in cfg.composio_apps.split(",") if a.strip()}
        if not key or not uid or "googlecalendar" not in apps:
            return

        def done(event: object) -> None:
            if not isinstance(event, dict):
                return
            if not meeting.title and event.get("title"):
                meeting.title = event["title"]
            if not meeting.participants and event.get("people"):
                meeting.participants = ", ".join(event["people"])
            meeting.emails = meeting.emails or ", ".join(event.get("emails") or [])
            try:
                meeting.save()
            except OSError:
                pass
            if self._meeting_live is meeting:
                who = f" with {meeting.participants}" if meeting.participants else ""
                self.toast.show_text(f"From your calendar: {meeting.display_title()}{who}"[:90])

        job = _BackgroundJob(lambda: composio.current_event(key, uid))
        job.done.connect(done)
        job.finished.connect(lambda j=job: (self._meeting_jobs.discard(j), j.deleteLater()))
        self._meeting_jobs.add(job)
        job.start()

    def _meeting_tasks(self) -> None:
        m = self._meeting_shown
        if m is None or not m.summary:
            return
        self.meeting_tasks_btn.setEnabled(False)
        self.meeting_tasks_btn.setText("Finding tasks...")
        config = self.config

        def reset() -> None:
            self.meeting_tasks_btn.setEnabled(True)
            self.meeting_tasks_btn.setText("Add tasks")

        def done(raw: object) -> None:
            reset()
            items = meetings.parse_tasks(str(raw))
            if not items:
                self.toast.show_text("No action items found in this meeting")
                return
            TasksDialog(items, m.display_title(), self).exec()

        def failed(msg: str) -> None:
            reset()
            self.toast.show_text(msg[:90])

        job = _BackgroundJob(lambda: ask_model(config, meetings.TASKS_PROMPT, meetings.tasks_input(m), 90.0))
        job.done.connect(done)
        job.failed.connect(failed)
        job.finished.connect(lambda j=job: (self._meeting_jobs.discard(j), j.deleteLater()))
        self._meeting_jobs.add(job)
        job.start()

    def add_tasks(self, where: str, items: list[dict], title: str) -> None:
        """Called by the tasks dialog: reminders here, or to-dos in an app after approval."""
        if where == "reminders":
            from datetime import datetime as _dt, timedelta as _td

            from . import reminders

            tomorrow_9 = (_dt.now() + _td(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
            for item in items:
                due = item.get("due") or ""
                try:
                    when = _dt.fromisoformat(due) if due else tomorrow_9
                except ValueError:
                    when = tomorrow_9
                if "T" not in due and due:
                    when = when.replace(hour=9, minute=0)  # a date only: remind that morning
                if when < _dt.now():
                    when = tomorrow_9
                reminders.add(when, item["task"])
            self.toast.show_text(f"Added {len(items)} reminder{'s' if len(items) != 1 else ''}")
            return
        calls = composio.task_calls(where, items, notes=f"From the meeting: {title}")
        self.app_calls_requested.emit(where, calls)

    def _send_meeting(self, where: str) -> None:
        m = self._meeting_shown
        if m is None or not m.summary:
            return
        notes = meetings.plain_summary(m.summary)[:6000]
        title = m.display_title()
        if where == "email":
            apps = {composio.norm(a) for a in self.config.composio_apps.split(",") if a.strip()}
            app = "outlook" if "outlook" in apps and "gmail" not in apps else "gmail"
            to = m.emails or m.participants
            if not to:
                self.toast.show_text("Add the people on the call first")
                return
            task = (
                f"Send an email to {to} with the subject '{title}: meeting notes'. Body: a short friendly line "
                f"saying these are the notes from the meeting, then the notes exactly as below.\n\n{notes}"
            )
        elif where == "notion":
            app = "notion"
            task = f"Create a new Notion page titled '{title}' with this content:\n\n{notes}"
        else:
            app = "googledocs"
            task = f"Create a new Google Doc titled '{title}' with this content:\n\n{notes}"
        self.toast.show_text("Preparing... you will be asked to approve")
        self.app_task_requested.emit(app, task)

    def _toggle_meeting_transcript(self) -> None:
        show = not self.meeting_transcript.isVisible()
        self.meeting_transcript.setVisible(show)
        self.meeting_tr_btn.setText("Hide transcript" if show else "Show transcript")

    def _refresh_meeting_list(self) -> None:
        while self.meeting_list.count():
            item = self.meeting_list.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        # The meeting being recorded, and the one open above, are not listed again.
        hidden = {m.id for m in (self._meeting_live, self._meeting_shown) if m is not None}
        items = [m for m in meetings.load_meetings(limit=20) if m.id not in hidden]
        self.meeting_recent_label.setVisible(bool(items))
        for m in items:
            row = QPushButton()
            row.setStyleSheet(
                f"QPushButton {{ background: {GLASS}; border: 1px solid {LINE}; border-radius: 14px; text-align: left; }}"
                f"QPushButton:hover {{ background: {GLASS_HOVER}; }}"
            )
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setMinimumHeight(58)
            h = QHBoxLayout(row)
            h.setContentsMargins(18, 10, 18, 10)
            text = QVBoxLayout()
            text.setSpacing(2)
            t = _label(m.display_title())
            t.setStyleSheet("font-size: 14px; font-weight: 600; background: transparent;")
            text.addWidget(t)
            when = datetime.fromtimestamp(m.started).strftime("%d %b, %I:%M %p")
            sub = f"{when}  \u00b7  " + (
                f"{max(1, round(m.duration_sec / 60))} min" if m.duration_sec else (m.source_name or "file")
            )
            if not m.summary:
                sub += "  \u00b7  not summarized"
            s = _label(sub, "Faint")
            s.setStyleSheet("background: transparent;")
            text.addWidget(s)
            for w in (t, s):
                w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            h.addLayout(text, 1)
            row.clicked.connect(lambda _=False, mm=m: self._show_meeting(mm))
            self.meeting_list.addWidget(row)

    def _delete_meeting(self) -> None:
        m = self._meeting_shown
        if m is None or m.id in self._meeting_workers:
            return
        answer = QMessageBox.question(
            self, "Delete recording", f"Delete \u201c{m.display_title()}\u201d? This cannot be undone."
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        m.delete()
        self._meeting_shown = None
        self.meeting_result.hide()
        self._refresh_meeting_list()
        self.toast.show_text("Deleted")

    def _save_meeting(self) -> None:
        m = self._meeting_shown
        if m is None:
            return
        safe = re.sub(r'[\\/:*?"<>|]+', " ", m.display_title()).strip() or "Meeting"
        default = Path.home() / "Documents" / f"{safe}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "Save summary", str(default), "Text file (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(m.as_text(), encoding="utf-8")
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

    def _add_setting_row(self, card: QFrame, title: str, desc: str, control: QWidget) -> QLabel:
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
        return t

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
        tour_btn = QPushButton("Show me")
        _cls(tour_btn, "Ghost")
        tour_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        tour_btn.clicked.connect(lambda: self.start_tour())
        self._add_setting_row(upd, "What's new", "A quick tour of the newest features", tour_btn)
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
        self.provider_combo = QComboBox()
        self.provider_combo.setMinimumWidth(240)
        self.provider_combo.setIconSize(QSize(18, 18))
        for p in providers.PROVIDERS:
            self.provider_combo.addItem(svg_to_icon(providers.logo_svg(p, TEXT), size=36), p.name, p.id)
        self.provider_combo.currentIndexChanged.connect(
            lambda _i: self._on_provider_changed(str(self.provider_combo.currentData()))
        )
        self._add_setting_row(prov, "Provider", "", self.provider_combo)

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
        self.model_row_lbl = self._add_setting_row(prov, "Cleanup model", "", model_wrap)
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
        self.hotkey_combo.currentIndexChanged.connect(lambda _i: self._on_shortcut_picked(self.hotkey_combo))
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
        p = providers.get(provider)
        models = {"gemini": GEMINI_MODELS, "openrouter": OPENROUTER_MODELS}.get(provider, p.models)
        current = self.config.model_for(provider)
        self.api_key_input.setPlaceholderText(p.key_hint)
        self.model_row_lbl.setText("Speech model" if p.speech_only else "Cleanup model")
        self.api_key_input.setText(self.config.api_key_for(provider))
        self.model_combo.clear()
        self.model_combo.addItems(models)
        self.model_combo.setCurrentText(current)
        self._set_status("", MUTED)

    def _load_from_config(self) -> None:
        was_loading = self._loading
        self._loading = True
        self.provider_combo.setCurrentIndex(max(0, self.provider_combo.findData(self.config.provider)))
        self._load_provider_fields(str(self.provider_combo.currentData()))
        self._apply_language(self.config.language_mode, animate=False)
        idx = self.hotkey_combo.findData(self.config.hotkey)
        if idx >= 0:
            self.hotkey_combo.setCurrentIndex(idx)
        idx = self.command_combo.findData(self.config.command_hotkey)
        if idx >= 0:
            self.command_combo.setCurrentIndex(idx)
        idx = self.ask_combo.findData(self.config.ask_hotkey)
        self.ask_combo.setCurrentIndex(max(0, idx))
        if self.routines_list.text() != self.config.routines:
            self.routines_list.set_text(self.config.routines)
        if self.contacts_list.text() != self.config.whatsapp_contacts:
            self.contacts_list.set_text(self.config.whatsapp_contacts)
        if self.composio_key_input.text() != self.config.composio_api_key:
            self.composio_key_input.setText(self.config.composio_api_key)
        self.refresh_composio_chips()
        self.trigger_seg.set_value(self.config.trigger_mode)
        idx = self.mic_combo.findData(self.config.mic_device_index)
        if idx >= 0:
            self.mic_combo.setCurrentIndex(idx)
        self.chk_autopaste.setChecked(self.config.auto_paste)
        self.chk_restore_clip.setChecked(self.config.restore_clipboard)
        self.chk_fillers.setChecked(self.config.remove_fillers)
        self.chk_punct.setChecked(self.config.smart_punctuation)
        self.vocab_input.setText(self.config.custom_vocabulary)
        self.snippet_list.set_items(self.config.snippets)
        self.chk_learn.setChecked(self.config.learn_from_fixes)
        self.chk_memory.setChecked(self.config.memory_enabled)
        self.app_style_list.set_items(self.config.app_styles)
        self.theme_seg.set_value(self.config.theme if self.config.theme in ("system", "light", "dark") else "system")
        self.chk_animated_bg.setChecked(self.config.animated_background)
        self.chk_sounds.setChecked(self.config.sound_effects)
        self.chk_meeting_mic.setChecked(self.config.meeting_mic)
        self.chk_meeting_speakers.setChecked(self.config.meeting_speakers)
        self.chk_detect_calls.setChecked(self.config.detect_calls)
        idx = self.meeting_speaker_combo.findData(self.config.meeting_speaker_device)
        self.meeting_speaker_combo.setCurrentIndex(max(0, idx))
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
        if self._loading or provider == self._active_provider:
            return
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
        elif self._active_provider == "openrouter":
            self.config.openrouter_api_key = key
            self.config.openrouter_model = model or OPENROUTER_MODELS[0]
        else:
            self.config.provider_keys = {**self.config.provider_keys, self._active_provider: key}
            self.config.provider_models = {**self.config.provider_models, self._active_provider: model}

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
        self.config.whatsapp_contacts = self.contacts_list.text()
        self.config.routines = self.routines_list.text()
        ask = self.ask_combo.currentData()
        self.config.ask_hotkey = str(ask) if ask is not None else ""
        self.config.trigger_mode = self.trigger_seg.value()  # type: ignore[assignment]
        self.config.mic_device_index = self.mic_combo.currentData()
        self.config.auto_paste = self.chk_autopaste.isChecked()
        self.config.restore_clipboard = self.chk_restore_clip.isChecked()
        self.config.remove_fillers = self.chk_fillers.isChecked()
        self.config.smart_punctuation = self.chk_punct.isChecked()
        self.config.custom_vocabulary = self.vocab_input.text().strip()
        self.config.snippets = self.snippet_list.items()
        self.config.learn_from_fixes = self.chk_learn.isChecked()
        self.config.memory_enabled = self.chk_memory.isChecked()
        self.config.app_styles = self.app_style_list.items()
        self.config.theme = self.theme_seg.value()
        self.config.animated_background = self.chk_animated_bg.isChecked()
        self.config.sound_effects = self.chk_sounds.isChecked()
        self.config.meeting_mic = self.chk_meeting_mic.isChecked()
        self.config.meeting_speakers = self.chk_meeting_speakers.isChecked()
        self.config.detect_calls = self.chk_detect_calls.isChecked()
        self.config.meeting_speaker_device = str(self.meeting_speaker_combo.currentData() or "")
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

    def history_changed(self) -> None:
        """A dictation was added or removed. Redrawing History takes a few hundred ms, so it waits
        until the window is open, and runs after the pill has updated."""
        if self.isVisible():
            QTimer.singleShot(0, lambda: self.refresh_history(animate=False))
        else:
            self._history_dirty = True

    def refresh_history(self, animate: bool = True) -> None:
        self._history_dirty = False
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

    def learn_correction(self, entry: HistoryEntry, text: str) -> list[str]:
        """A fix the user made in the app itself: update History and learn the new terms."""
        old = entry.text
        try:
            self.history.update(entry, text)
        except Exception:
            pass
        vocab, added = merge_vocabulary(self.config.custom_vocabulary, learned_terms(old, text))
        if added:
            was_loading, self._loading = self._loading, True
            self.vocab_input.setText(vocab)
            self._loading = was_loading
            self._save_settings()
        self.refresh_history(animate=False)
        return added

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
        if getattr(self, "_history_dirty", False):
            self.refresh_history(animate=False)
        if getattr(self, "_pending_tour", None):
            QTimer.singleShot(700, self._start_pending_tour)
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
