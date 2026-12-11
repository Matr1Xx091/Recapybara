"""Dialogs inside the main window: the window dims and a card appears in the middle, no separate system window."""
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from recapybara.ui import theme


class Overlay(QWidget):
    """Covers the whole parent window; one card at a time. Esc or a click beside the card = cancel."""

    closed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.card = QFrame(self)
        self.card.setObjectName("card")
        self.card.setStyleSheet(f"QFrame#card {{ background: {theme.SURFACE}; border: 1px solid {theme.BORDER_STRONG};"
                                " border-radius: 14px; }")
        self._lay = QVBoxLayout(self.card)
        self._lay.setContentsMargins(20, 18, 20, 16)
        self._content: QWidget | None = None
        self._on_cancel = None
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, e) -> bool:
        if obj is self.parent() and e.type() == QEvent.Type.Resize and self.isVisible():
            self._fit()
        return False

    def open(self, content: QWidget, on_cancel=None) -> None:
        self.dismiss(silent=True)
        self._content = content
        self._on_cancel = on_cancel
        self._lay.addWidget(content)
        self.show()
        self.raise_()
        self._fit()
        self.setFocus()

    def dismiss(self, silent: bool = False) -> None:
        if self._content is not None:
            self._lay.removeWidget(self._content)
            self._content.deleteLater()
            self._content = None
        was = self.isVisible()
        self.hide()
        if was and not silent:
            self.closed.emit()

    def cancel(self) -> None:
        cb, self._on_cancel = self._on_cancel, None
        self.dismiss()
        if cb:
            cb()

    def _fit(self) -> None:
        p = self.parent()
        self.setGeometry(0, 0, p.width(), p.height())
        w = min(560 if getattr(self._content, "wide", False) else 440, self.width() - 32)
        self.card.setFixedWidth(w)
        h = self.card.heightForWidth(w) if self.card.hasHeightForWidth() else self.card.sizeHint().height()
        h = min(max(h, self.card.minimumSizeHint().height()), self.height() - 32)
        self.card.setFixedHeight(h)
        self.card.move((self.width() - w) // 2, max(16, (self.height() - h) // 2))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(5, 7, 14, 165))

    def mousePressEvent(self, e) -> None:
        if not self.card.geometry().contains(e.position().toPoint()):
            self.cancel()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self.cancel()
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._content is not None:
            ok = self._content.findChild(QPushButton, "primary") or self._content.findChild(QPushButton, "dangerText")
            if ok:
                ok.click()
        else:
            super().keyPressEvent(e)


def confirm_card(title: str, text: str, ok_text: str, on_ok, overlay: Overlay, cancel_text: str = "Отмена",
                 danger: bool = False) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    t = QLabel(title)
    t.setObjectName("cardTitle")
    t.setStyleSheet("font-size: 12pt;")
    body = QLabel(text)
    body.setWordWrap(True)
    body.setObjectName("muted")
    body.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    cancel = QPushButton(cancel_text)
    cancel.clicked.connect(overlay.cancel)
    ok = QPushButton(ok_text)
    ok.setObjectName("primary")
    if danger:
        ok.setStyleSheet(f"QPushButton {{ background: {theme.ERROR}; color: #1a0b0b; border: none; }}")
    ok.setCursor(Qt.CursorShape.PointingHandCursor)

    def accept():
        overlay.dismiss()
        on_ok()

    ok.clicked.connect(accept)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(cancel)
    row.addWidget(ok)
    lay.addWidget(t)
    lay.addWidget(body)
    lay.addSpacing(4)
    lay.addLayout(row)
    return w
