"""Popup that shows the answer to an ask-mode question.

It never takes keyboard focus, so "Insert" can paste the answer into the
window the user was working in.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget

FONT = "font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;"
WIDTH = 440
MAX_ANSWER_HEIGHT = 360


class AnswerPopup(QWidget):
    insert_requested = Signal(str)
    copy_requested = Signal(str)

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
        buttons.addStretch()
        self.copy_btn = self._button("Copy", primary=False)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.plain_answer()))
        self.insert_btn = self._button("Insert", primary=True)
        self.insert_btn.setToolTip("Paste the answer where your cursor is")
        self.insert_btn.clicked.connect(self._on_insert)
        buttons.addWidget(self.copy_btn)
        buttons.addWidget(self.insert_btn)
        lay.addLayout(buttons)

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

    def plain_answer(self) -> str:
        return self.answer.toPlainText().strip()

    def _on_insert(self) -> None:
        self.hide()
        self.insert_requested.emit(self.plain_answer())

    def show_answer(self, question: str, answer: str, near: QRect) -> None:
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
