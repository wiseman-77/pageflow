"""Popup that shows the answer to an ask-mode question.

It never takes keyboard focus, so "Insert" can paste the answer into the
window the user was working in.
"""

from __future__ import annotations

import re
import time

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QTextCharFormat, QTextCursor, QTextDocument
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from .speech import Speaker

FONT = "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;"
WIDTH = 440
MAX_ANSWER_HEIGHT = 360
TEXT_COLOR = "#F5F5F5"
# A streamed answer is revealed word by word: each word fades in over FADE_SEC,
# at WORDS_PER_SEC, plus CATCH_UP words a second for every word still waiting.
WORDS_PER_SEC = 20.0
CATCH_UP = 0.7
FADE_SEC = 0.45
_TOKEN = re.compile(r"\s*\S+")  # a word with the spaces and line breaks before it
_WORD = re.compile(r"\S+")


class AnswerPopup(QWidget):
    insert_requested = Signal(str)
    copy_requested = Signal(str)
    approve_requested = Signal(object)  # the app actions the user approved
    connect_requested = Signal(str)  # an app to connect
    offer_accepted = Signal(object)  # the payload of an offer the user accepted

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
        self.setFixedWidth(WIDTH)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("AskCard")
        card.setStyleSheet(
            "#AskCard { background: #1C1C1E; border: 1px solid #3A3A3F; border-radius: 14px; }"
            f"QLabel {{ background: transparent; {FONT} }}"
        )
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 12, 14)
        lay.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("Ask PageFlow")
        title.setStyleSheet("color: #A3A3A3; font-size: 11px; font-weight: 600; letter-spacing: 1px;")
        head.addWidget(title)
        self.thread_label = QLabel()  # "Follow-up 2" while a conversation goes on
        self.thread_label.setStyleSheet(
            "color: #7AB8FF; font-size: 11px; font-weight: 600; background: #1F2A38;"
            " border-radius: 8px; padding: 1px 8px;"
        )
        self.thread_label.hide()
        head.addSpacing(6)
        head.addWidget(self.thread_label)
        head.addStretch()
        close = QPushButton("✕")
        close.setFixedSize(QSize(26, 26))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setToolTip("Close")
        close.setStyleSheet(
            "QPushButton { background: transparent; color: #A3A3A3; border: none; border-radius: 13px; font-size: 12px; }"
            "QPushButton:hover { background: #2C2C30; color: #F5F5F5; }"
        )
        close.clicked.connect(self.hide)
        self._speaker = Speaker()
        self._speak_timer = QTimer(self)
        self._speak_timer.setInterval(300)
        self._speak_timer.timeout.connect(self._check_speaking)
        head.addWidget(close)
        lay.addLayout(head)

        self.question = QLabel()
        self.question.setWordWrap(True)
        self.question.setStyleSheet("color: #D4D4D4; font-size: 13px; font-style: italic;")
        lay.addWidget(self.question)

        self.answer = QTextBrowser()
        self.answer.setOpenExternalLinks(True)
        self.answer.setFrameShape(QFrame.Shape.NoFrame)
        self.answer.setStyleSheet(
            f"QTextBrowser {{ background: transparent; color: #F5F5F5; {FONT} font-size: 14px; border: none; }}"
            "QScrollBar:vertical { background: transparent; width: 8px; }"
            "QScrollBar::handle:vertical { background: #4A4A50; border-radius: 3px; min-height: 30px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        self.answer.document().setDocumentMargin(0)
        self.answer.document().setDefaultStyleSheet("a { color: #7AB8FF; text-decoration: none; }")
        lay.addWidget(self.answer)

        self.hint = QLabel()  # how to ask a follow-up
        self.hint.setStyleSheet("color: #8A8A8E; font-size: 12px;")
        self.hint.hide()
        lay.addWidget(self.hint)

        buttons = QHBoxLayout()
        self.read_btn = self._button("Read aloud", primary=False)
        self.read_btn.setToolTip("Hear the answer")
        self.read_btn.clicked.connect(self._toggle_read)
        buttons.addWidget(self.read_btn)
        buttons.addStretch()
        self.copy_btn = self._button("Copy", primary=False)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.plain_answer()))
        self.insert_btn = self._button("Insert", primary=True)
        self.insert_btn.setToolTip("Paste the answer where your cursor is")
        self.insert_btn.clicked.connect(self._on_insert)
        buttons.addWidget(self.copy_btn)
        buttons.addWidget(self.insert_btn)
        # Approval mode: nothing is sent or changed until Approve is pressed.
        self.cancel_btn = self._button("Cancel", primary=False)
        self.cancel_btn.clicked.connect(self.hide)
        self.approve_btn = self._button("Approve", primary=True)
        self.approve_btn.setToolTip("Run these actions in your apps")
        self.approve_btn.clicked.connect(self._on_approve)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.approve_btn)
        lay.addLayout(buttons)
        self._pending: object = None
        self._target = ""
        self._tokens: list[str] = []
        self._shown = 0.0
        self._births: list[float] = []
        self._streaming = False
        self._near = QRect()
        self._last_tick = 0.0
        self._height_goal = 24
        self._reveal = QTimer(self)
        self._reveal.setTimerType(Qt.TimerType.PreciseTimer)
        self._reveal.setInterval(16)
        self._reveal.timeout.connect(self._tick)
        self._set_mode(approval=False)

    @staticmethod
    def _button(text: str, primary: bool) -> QPushButton:
        btn = QPushButton(text)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            style = (
                "QPushButton { background: #F5F5F5; color: #111111; border: none; border-radius: 9px;"
                f" padding: 6px 14px; font-weight: 600; {FONT} }}"
                "QPushButton:hover { background: #FFFFFF; }"
            )
        else:
            style = (
                "QPushButton { background: transparent; color: #F5F5F5; border: 1px solid #3A3A3F;"
                f" border-radius: 9px; padding: 6px 14px; {FONT} }}"
                "QPushButton:hover { background: #2C2C30; }"
            )
        btn.setStyleSheet(style)
        return btn

    def read_aloud(self) -> None:
        """Start reading the answer (the daily briefing reads itself)."""
        if not self._speaker.is_speaking():
            self._toggle_read()

    def _toggle_read(self) -> None:
        if self._speaker.is_speaking():
            self._stop_reading()
            return
        if self._speaker.speak(self.plain_answer()):
            self.read_btn.setText("Stop reading")
            self._speak_timer.start()

    def _check_speaking(self) -> None:
        if not self._speaker.is_speaking():
            self._stop_reading()

    def _stop_reading(self) -> None:
        self._speaker.stop()
        self._speak_timer.stop()
        self.read_btn.setText("Read aloud")

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt name)
        self._stop_reading()  # closing the answer also stops the voice
        self._reveal.stop()
        self._streaming = False
        self.thread_label.hide()
        self.hint.hide()
        super().hideEvent(event)

    def waiting_for_user(self) -> bool:
        """True while the popup asks for approval or a connection, not showing an answer."""
        return self._pending is not None

    def set_follow_up(self, turns: int, keys: str) -> None:
        """Show that the next question can build on this answer (turns = answers so far)."""
        self.thread_label.setText(f"Follow-up {turns - 1}")
        self.thread_label.setVisible(turns > 1)
        self.hint.setText(f"Hold {keys} again to ask a follow-up" if keys else "")
        self.hint.setVisible(bool(keys))
        if self.isVisible():
            self.adjustSize()
            self.move(self._position_near(self._near))

    def plain_answer(self) -> str:
        """The whole answer as plain text, even while it is still being revealed."""
        doc = QTextDocument()
        doc.setMarkdown(self._target)
        return doc.toPlainText().strip()

    def _set_mode(self, approval: bool) -> None:
        if approval:
            self.thread_label.hide()
            self.hint.hide()
        for b in (self.read_btn, self.copy_btn, self.insert_btn):
            b.setVisible(not approval)
        for b in (self.cancel_btn, self.approve_btn):
            b.setVisible(approval)
        self.cancel_btn.setText("Cancel")
        if not approval:
            self._pending = None

    def _on_approve(self) -> None:
        pending, self._pending = self._pending, None
        self.hide()
        if isinstance(pending, tuple) and pending and pending[0] == "offer":
            self.offer_accepted.emit(pending[1])
        elif isinstance(pending, str):
            self.connect_requested.emit(pending)
        elif pending:
            self.approve_requested.emit(pending)

    def show_offer(self, title: str, text: str, button: str, payload: object, near: QRect, timeout_ms: int = 0) -> None:
        """A question with one action button (and Not now). Hides itself after timeout_ms if unanswered."""
        self.show_answer(title, text, near)
        self._set_mode(approval=True)
        self.approve_btn.setText(button)
        self.approve_btn.setToolTip("")
        self.cancel_btn.setText("Not now")
        token = ("offer", payload)
        self._pending = token
        self.adjustSize()
        if timeout_ms:
            QTimer.singleShot(timeout_ms, lambda: self._pending is token and self.hide())

    def show_connect(self, question: str, details: str, app: str, name: str, near: QRect) -> None:
        self.show_answer(question, details, near)
        self._set_mode(approval=True)
        self.approve_btn.setText(f"Connect {name}")
        self.approve_btn.setToolTip(f"Sign in to {name} in your browser")
        self._pending = app
        self.adjustSize()

    def show_approval(self, question: str, details: str, pending: object, near: QRect) -> None:
        self.show_answer(question, details, near)
        self._set_mode(approval=True)
        self.approve_btn.setText("Approve")
        self.approve_btn.setToolTip("Run these actions in your apps")
        self._pending = pending
        self.adjustSize()

    def _on_insert(self) -> None:
        self.hide()
        self.insert_requested.emit(self.plain_answer())

    def stream_answer(self, question: str, answer: str, near: QRect) -> None:
        """Show an answer that is still arriving. Words appear one by one and fade in,
        at a calm pace that speeds up when the reply gets far ahead."""
        self._near = near
        if not self._streaming or not self.isVisible() or self._pending is not None:
            self._begin(question, near)
        elif question and self.question.text() != question:
            self.question.setText(question)
            self.question.setVisible(True)
        self._streaming = True
        self._set_target(answer)

    def finish_answer(self, question: str, answer: str, near: QRect) -> None:
        """The whole answer: lets a running reveal finish it, or shows it straight away."""
        if self._streaming and self.isVisible() and self._pending is None:
            self._streaming = False
            if question:
                self.question.setText(question)
                self.question.setVisible(True)
            self._set_target(answer)
            return
        self.show_answer(question, answer, near)

    def show_answer(self, question: str, answer: str, near: QRect) -> None:
        self._stop_reading()
        self._reveal.stop()
        self._streaming = False
        self._set_mode(approval=False)
        self._height_goal = -1
        self.question.setText(question)
        self.question.setVisible(bool(question))
        self._target = answer
        self._tokens = _TOKEN.findall(answer)
        self._shown = float(len(self._tokens))
        self._births = []
        self.answer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.answer.setMarkdown(answer)
        self._fit(near)
        self.show()
        self.raise_()

    # The word-by-word reveal.

    def _begin(self, question: str, near: QRect) -> None:
        self._stop_reading()
        self._set_mode(approval=False)
        self.question.setText(question)
        self.question.setVisible(bool(question))
        self._target, self._tokens, self._shown, self._births = "", [], 0.0, []
        self.answer.clear()
        self.answer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._fit(near)
        self._height_goal = self.answer.height()
        self.show()
        self.raise_()

    def _set_target(self, answer: str) -> None:
        self._target = answer
        self._tokens = _TOKEN.findall(answer)
        self._shown = min(self._shown, float(len(self._tokens)))
        if not self._reveal.isActive():
            self._last_tick = time.monotonic()
            self._reveal.start()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now
        total = len(self._tokens)
        before = int(self._shown)
        if before < total:
            behind = total - self._shown
            self._shown = min(float(total), self._shown + (WORDS_PER_SEC + behind * CATCH_UP) * dt)
            self._births.extend([now] * (int(self._shown) - before))
        fading = any(now - b < FADE_SEC for b in self._births[-12:])
        if int(self._shown) != before or fading:
            self._render(now)
        growing = self._ease_height()
        if not (fading or growing or self._streaming) and int(self._shown) >= total:
            self._reveal.stop()  # everything shown and settled
            self._births = []
            self.answer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def _ease_height(self) -> bool:
        """Move the answer's height a step toward the text's height. True while still moving."""
        current = self.answer.height()
        if current == self._height_goal:
            return False
        gap = self._height_goal - current
        step = gap * 0.22
        step = int(step) if abs(step) >= 1 else (1 if gap > 0 else -1)
        self.answer.setFixedHeight(current + step)
        self.adjustSize()
        self.move(self._position_near(self._near))
        bar = self.answer.verticalScrollBar()
        bar.setValue(bar.maximum())  # keep the newest line in view while the box grows
        return True

    def _render(self, now: float) -> None:
        n = int(self._shown)
        text = "".join(self._tokens[:n])
        # Close a bold or code mark that is still open, so it does not flash as raw ** or `.
        if text.count("**") % 2:
            text += "**"
        if text.count("`") % 2:
            text += "`"
        bar = self.answer.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.answer.setMarkdown(text)
        doc = self.answer.document()
        spans = [m.span() for m in _WORD.finditer(doc.toPlainText())]
        cursor = QTextCursor(doc)
        for i, born in enumerate(reversed(self._births[-min(len(spans), 12):])):
            age = (now - born) / FADE_SEC
            if age >= 1:
                break
            start, stop = spans[-1 - i]
            cursor.setPosition(stop)
            color = QColor(cursor.charFormat().foreground().color())
            if cursor.charFormat().foreground().style() == Qt.BrushStyle.NoBrush:
                color = QColor(TEXT_COLOR)
            eased = 1 - (1 - max(0.0, age)) ** 3  # ease-out: quick start, soft landing
            color.setAlphaF(eased)
            cursor.setPosition(start)
            cursor.setPosition(stop, QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            cursor.mergeCharFormat(fmt)
        self.answer.document().setTextWidth(WIDTH - 32)
        doc_height = int(self.answer.document().size().height()) + 6
        self._height_goal = min(MAX_ANSWER_HEIGHT, max(24, doc_height))
        if self._height_goal >= MAX_ANSWER_HEIGHT:
            self.answer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if at_end:
            bar.setValue(bar.maximum())

    def _fit(self, near: QRect) -> None:
        self._near = near
        self.answer.document().setTextWidth(WIDTH - 32)
        doc_height = int(self.answer.document().size().height()) + 6
        height = min(MAX_ANSWER_HEIGHT, max(24, doc_height))
        if self.answer.height() != height:
            self.answer.setFixedHeight(height)
            self.adjustSize()
            self.move(self._position_near(near))
        elif not self.isVisible():
            self.adjustSize()
            self.move(self._position_near(near))

    def _position_near(self, pill: QRect) -> QPoint:
        """Above the pill when it sits low on the screen, below it otherwise."""
        screen = QGuiApplication.screenAt(pill.center()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        size = self.sizeHint()
        x = pill.center().x() - size.width() // 2
        if pill.center().y() > geo.center().y():
            y = pill.top() - size.height() - 10
        else:
            y = pill.bottom() + 10
        x = max(geo.left() + 8, min(x, geo.right() - size.width() - 8))
        y = max(geo.top() + 8, min(y, geo.bottom() - size.height() - 8))
        return QPoint(x, y)
