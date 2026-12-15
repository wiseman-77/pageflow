"""Popup that shows the answer to an ask-mode question.

It never takes keyboard focus, so "Insert" can paste the answer into the
window the user was working in.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from .speech import Speaker

FONT = "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;"
WIDTH = 440
MAX_ANSWER_HEIGHT = 360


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
        super().hideEvent(event)

    def plain_answer(self) -> str:
        return self.answer.toPlainText().strip()

    def _set_mode(self, approval: bool) -> None:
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

    def show_answer(self, question: str, answer: str, near: QRect) -> None:
        self._stop_reading()
        self._set_mode(approval=False)
        self.question.setText(question)
        self.question.setVisible(bool(question))
        self.answer.setMarkdown(answer)
        self.answer.document().setTextWidth(WIDTH - 32)
        doc_height = int(self.answer.document().size().height()) + 6
        self.answer.setFixedHeight(min(MAX_ANSWER_HEIGHT, max(24, doc_height)))
        self.adjustSize()
        self.move(self._position_near(near))
        self.show()
        self.raise_()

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
