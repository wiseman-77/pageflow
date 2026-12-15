"""A guided tour of what is new: show, don't tell.

After an update the dashboard dims, and a spotlight travels to each new
feature in turn (switching pages and scrolling as needed), with a small card
beside it that says what it does in a sentence or two.

Steps are listed per version in STEPS. A user who skipped several versions
sees the steps of each one newer than the version they last saw.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .updater import parse_version


@dataclass
class Step:
    version: str  # the release that brought the feature
    page: int  # sidebar and stack index to show (-1: stay)
    target: str  # attribute or "name:arg" the dashboard resolves to a widget
    title: str
    text: str


# Page indexes: 0 Home, 1 Language & style, 2 Snippets, 3 Commands, 4 Ask & Control,
# 5 Apps, 6 Transcribe, 7 Summarize, 8 History, 9 Settings.
STEPS: list[Step] = [
    Step(
        "1.5.0", 0, "quick_card",
        "Changed your mind? Say “scratch that”",
        "Right after a dictation, hold your shortcut and say “scratch that”. PageFlow removes what it just typed.",
    ),
    Step(
        "1.5.0", 1, "row:chk_learn",
        "It learns from your fixes",
        "Correct a name right after dictating, and PageFlow spells it your way from then on.",
    ),
    Step(
        "1.5.0", 4, "example:Your day",
        "Ask “What’s my day?”",
        "PageFlow reads out today’s meetings, unread email and reminders. Connect Gmail and Google Calendar on Apps for the full picture.",
    ),
    Step(
        "1.5.0", 4, "example:About your screen",
        "Ask about your screen",
        "“What does this error mean?” PageFlow looks at the window in front of you and answers.",
    ),
    Step(
        "1.5.0", -1, "nav:7",
        "Meeting tasks, done for you",
        "After a meeting, press Add tasks in Summarize. Action items become reminders, Todoist tasks or Google Tasks.",
    ),
    Step(
        "1.6.0", 4, "example:Show me how",
        "It points, then guides",
        "Ask \u201cwhere is ...?\u201d and a ring lights up the button. Ask \u201cwalk me through ...\u201d and PageFlow shows each step on screen as you click.",
    ),
    Step(
        "1.6.0", 4, "example:Follow-ups",
        "Keep the conversation going",
        "While an answer is open, ask again: \u201cand what about ...?\u201d. PageFlow remembers what it just said. Answers now appear word by word, too.",
    ),
    Step(
        "1.6.0", 4, "memory_card",
        "PageFlow remembers you",
        "Say \u201cremember that Rahul is my manager\u201d, and later just \u201cemail Rahul\u201d. You can see and delete everything it keeps here.",
    ),
    Step(
        "1.5.0", 3, "row:command_combo",
        "One more shortcut",
        "Ctrl + Win + Shift is now one of the Commands shortcuts.",
    ),
]


def steps_between(seen: str, current: str) -> list[Step]:
    """Steps for versions newer than `seen` and no newer than `current`."""
    low, high = parse_version(seen), parse_version(current)
    return [s for s in STEPS if low < parse_version(s.version) <= high]


class _Bubble(QFrame):
    """The small card next to the spotlight."""

    def __init__(self, parent: QWidget, colors: dict) -> None:
        super().__init__(parent)
        self.setObjectName("TourBubble")
        self.setFixedWidth(330)
        self.setStyleSheet(
            f"#TourBubble {{ background: {colors['card']}; border: 1px solid {colors['line']}; border-radius: 16px; }}"
            f"#TourBubble QLabel {{ background: transparent; }}"
        )
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(6)
        self.counter = QLabel()
        self.counter.setStyleSheet(f"color: {colors['accent']}; font-size: 12px; font-weight: 600;")
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"color: {colors['text']}; font-size: 16px; font-weight: 650;")
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setStyleSheet(f"color: {colors['muted']}; font-size: 13px; line-height: 140%;")
        v.addWidget(self.counter)
        v.addWidget(self.title)
        v.addWidget(self.text)
        v.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.skip = QPushButton("Skip tour")
        self.skip.setProperty("class", "Ghost")
        self.extra = QPushButton("All changes")
        self.extra.setProperty("class", "Ghost")
        self.back = QPushButton("Back")
        self.back.setProperty("class", "Ghost")
        self.next = QPushButton("Next")
        self.next.setProperty("class", "Primary")
        row.addWidget(self.skip)
        row.addWidget(self.extra)
        row.addStretch()
        row.addWidget(self.back)
        row.addWidget(self.next)
        for b in (self.skip, self.extra, self.back, self.next):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        v.addLayout(row)


class TourOverlay(QWidget):
    """Dims the window and walks a spotlight through the steps."""

    finished = Signal()
    PAD = 8  # room around the highlighted widget
    GAP = 16  # space between the spotlight and the card

    def __init__(
        self,
        window: QWidget,
        steps: list[Step],
        resolve: Callable[[Step], QWidget | None],
        go_to_page: Callable[[int], None],
        colors: dict,
        on_all_changes: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(window)
        self._window = window
        self._steps = steps
        self._resolve = resolve
        self._go_to_page = go_to_page
        self._colors = colors
        self._index = -1
        self._hole = QRectF()
        self._target: QWidget | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._bubble = _Bubble(self, colors)
        self._bubble.next.clicked.connect(self.next_step)
        self._bubble.back.clicked.connect(self.previous_step)
        self._bubble.skip.clicked.connect(self.close_tour)
        self._has_extra = on_all_changes is not None
        if on_all_changes is not None:
            self._bubble.extra.clicked.connect(on_all_changes)
        self._bubble.extra.hide()
        self._move = QVariantAnimation(self)
        self._move.setDuration(420)
        self._move.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._move.valueChanged.connect(self._on_hole_moved)
        window.installEventFilter(self)
        self.setGeometry(window.rect())

    # ----- control ------------------------------------------------------

    def start(self) -> None:
        self.show()
        self.raise_()
        self.setFocus()
        self._show(0)

    def next_step(self) -> None:
        if self._index + 1 >= len(self._steps):
            self.close_tour()
        else:
            self._show(self._index + 1)

    def previous_step(self) -> None:
        if self._index > 0:
            self._show(self._index - 1)

    def close_tour(self) -> None:
        self._window.removeEventFilter(self)
        self.hide()
        self.deleteLater()
        self.finished.emit()

    # ----- steps --------------------------------------------------------

    def _show(self, index: int) -> None:
        self._index = index
        step = self._steps[index]
        if step.page >= 0:
            self._go_to_page(step.page)
        b = self._bubble
        b.counter.setText(f"New  ·  {index + 1} of {len(self._steps)}")
        b.title.setText(step.title)
        b.text.setText(step.text)
        b.back.setVisible(index > 0)
        last = index == len(self._steps) - 1
        b.next.setText("Done" if last else "Next")
        b.skip.setVisible(not last)
        b.extra.setVisible(last and self._has_extra)
        b.adjustSize()
        target = self._resolve(step)
        self._target = target
        if target is not None:
            self._scroll_into_view(target)
        # Let the page switch and the scroll settle, then travel there.
        QTimer.singleShot(260, self._travel)

    def _scroll_into_view(self, target: QWidget) -> None:
        parent = target.parentWidget()
        while parent is not None and not isinstance(parent, QAbstractScrollArea):
            parent = parent.parentWidget()
        if parent is not None and hasattr(parent, "ensureWidgetVisible"):
            parent.ensureWidgetVisible(target, 0, 140)

    def _target_rect(self) -> QRectF:
        t = self._target
        if t is None or not t.isVisible():
            # Nothing to point at: a small spot in the middle, card below it.
            c = self.rect().center()
            return QRectF(c.x() - 1, c.y() - 60, 2, 2)
        top_left = t.mapTo(self._window, QPoint(0, 0))
        r = QRectF(top_left.x(), top_left.y(), t.width(), t.height())
        return r.adjusted(-self.PAD, -self.PAD, self.PAD, self.PAD)

    def _travel(self) -> None:
        if self._index < 0:
            return
        end = self._target_rect()
        if self._hole.isNull():
            self._on_hole_moved(end)
            return
        self._move.stop()
        self._move.setStartValue(self._hole)
        self._move.setEndValue(end)
        self._move.start()

    def _on_hole_moved(self, rect: object) -> None:
        self._hole = QRectF(rect)  # type: ignore[arg-type]
        self._place_bubble()
        self.update()

    def _place_bubble(self) -> None:
        b, hole, area = self._bubble, self._hole, self.rect()
        w, h, gap, margin = b.width(), b.sizeHint().height(), self.GAP, 16
        b.resize(w, h)
        spots = [
            (hole.right() + gap, hole.center().y() - h / 2),  # right
            (hole.center().x() - w / 2, hole.bottom() + gap),  # below
            (hole.center().x() - w / 2, hole.top() - gap - h),  # above
            (hole.left() - gap - w, hole.center().y() - h / 2),  # left
        ]
        chosen = None
        for x, y in spots:
            if x >= margin and y >= margin and x + w <= area.width() - margin and y + h <= area.height() - margin:
                chosen = (x, y)
                break
        if chosen is None:  # nothing fits fully: the best spot, kept inside the window
            x, y = spots[1] if hole.bottom() + gap + h < area.height() else spots[2]
            chosen = (x, y)
        x = min(max(margin, chosen[0]), area.width() - w - margin)
        y = min(max(margin, chosen[1]), area.height() - h - margin)
        b.move(int(x), int(y))
        b.raise_()

    # ----- painting and events ------------------------------------------

    def paintEvent(self, event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        hole = QPainterPath()
        if self._hole.width() > 4:
            hole.addRoundedRect(self._hole, 14, 14)
        p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 150 if self._colors.get("dark") else 140))
        if self._hole.width() > 4:
            ring = QColor(self._colors["accent"])
            p.setPen(QPen(ring, 2))
            p.drawRoundedRect(self._hole, 14, 14)
        p.end()

    def mousePressEvent(self, event: object) -> None:
        event.accept()  # the rest of the window waits while the tour is open

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close_tour()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.next_step()
        elif key == Qt.Key.Key_Left:
            self.previous_step()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._window and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._window.rect())
            QTimer.singleShot(0, self._travel)
        return False
