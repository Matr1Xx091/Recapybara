from PySide6.QtCore import Property, QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QPushButton,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from recapybara.ui import icons, theme


class HintLabel(QLabel):
    """Grey wrapped hint for form rows. QFormLayout sizes height-for-width rows for a narrower width than they
    really get, so multi-line hints sat in a much taller row with empty space above and below. This label reports
    the exact height for its current width instead (and re-reports it when the width changes)."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setObjectName("faint")
        self.setWordWrap(True)
        self._w = 0

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return False

    def _height(self) -> int:
        w = self.width() if self.width() > 50 else 300
        return QLabel.heightForWidth(self, w) if self.text() else 0

    def sizeHint(self) -> QSize:
        return QSize(120, self._height())

    def minimumSizeHint(self) -> QSize:
        return QSize(80, self._height())

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.updateGeometry()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if e.size().width() != self._w:
            self._w = e.size().width()
            self.updateGeometry()


class ElidedLabel(QLabel):
    """One-line label that shrinks with «…» instead of pushing its neighbours: the status chips share one narrow
    row, and long texts (model loading, materials) used to overlap each other."""

    def __init__(self, text: str = "", min_chars: int = 6, parent=None):
        super().__init__(parent)
        self._full = ""
        self._min_chars = min_chars
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self._full = text or ""
        self.updateGeometry()
        self._elide()

    def text(self) -> str:
        return self._full

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full) + 2, fm.height())

    def minimumSizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(min(self.sizeHint().width(), fm.averageCharWidth() * self._min_chars), fm.height())

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width()))
        if shown != super().text():
            QLabel.setText(self, shown)


class ToggleSwitch(QAbstractButton):
    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self) -> QSize:
        return QSize(38, 22)

    def _animate(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _get(self) -> float:
        return self._pos

    def _set(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, _get, _set)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.EnabledChange:
            self.setCursor(Qt.CursorShape.PointingHandCursor if self.isEnabled() else Qt.CursorShape.ArrowCursor)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 2, self.width() - 2, self.height() - 4)
        off, on = QColor(theme.SURFACE_3), QColor(theme.ACCENT)
        enabled = self.isEnabled()
        if not enabled:
            off, on = QColor(theme.SURFACE_2), QColor(theme.BORDER)
        track = QColor(int(off.red() + (on.red() - off.red()) * self._pos),
                       int(off.green() + (on.green() - off.green()) * self._pos),
                       int(off.blue() + (on.blue() - off.blue()) * self._pos))
        p.setPen(QPen(QColor(theme.BORDER_STRONG), 1) if self._pos < 0.5 else Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        x = r.left() + 3 + (r.width() - d - 6) * self._pos
        p.setPen(Qt.PenStyle.NoPen)
        if enabled:
            p.setBrush(QColor("#ffffff") if self._pos > 0.5 else QColor(theme.MUTED))
        else:
            p.setBrush(QColor(theme.FAINT))
        p.drawEllipse(QRectF(x, r.top() + 3, d, d))


class SwitchRow(QWidget):
    toggled = Signal(bool)

    def __init__(self, text: str, checked: bool, hint: str = "", parent=None):
        super().__init__(parent)
        self.switch = ToggleSwitch(checked)
        self.switch.toggled.connect(self.toggled)
        label = QLabel(text)
        label.setWordWrap(True)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(label)
        if hint:
            h = QLabel(hint)
            h.setObjectName("faint")
            h.setWordWrap(True)
            col.addWidget(h)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.addLayout(col, 1)
        lay.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.switch.toggle()

    def isChecked(self) -> bool:
        return self.switch.isChecked()

    def setChecked(self, v: bool) -> None:
        self.switch.setChecked(v)


class Segmented(QFrame):
    """Pill buttons; exclusive (one value) or multi-select."""

    changed = Signal()

    def __init__(self, options: dict[str, str], exclusive: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("segFrame")
        self.exclusive = exclusive
        self.buttons: dict[str, QPushButton] = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(exclusive)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        for key, text in options.items():
            b = QPushButton(text)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[key] = b
        self.group.buttonClicked.connect(lambda _b: self.changed.emit())

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.EnabledChange:  # no "clickable" hand over buttons that do nothing
            cur = Qt.CursorShape.PointingHandCursor if self.isEnabled() else Qt.CursorShape.ArrowCursor
            for b in self.buttons.values():
                b.setCursor(cur)

    def value(self) -> str:
        return next((k for k, b in self.buttons.items() if b.isChecked()), "")

    def values(self) -> list[str]:
        return [k for k, b in self.buttons.items() if b.isChecked()]

    def set_value(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)

    def set_values(self, keys: list[str]) -> None:
        for k, b in self.buttons.items():
            b.setChecked(k in keys)

    def set_hidden(self, keys: list[str]) -> None:
        """Buttons for these keys disappear (the chosen one always stays)."""
        for k, b in self.buttons.items():
            b.setVisible(k not in keys or b.isChecked())


class LevelBar(QWidget):
    def __init__(self, color: str = theme.OK, parent=None, height: int = 6):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedHeight(height)
        self.setMinimumWidth(30)
        self._v = 0.0
        self._target = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)

    def set_level(self, v: float) -> None:
        self._target = max(self._target, v)
        if not self._timer.isActive():
            self._timer.start()

    def reset(self) -> None:
        self._v = self._target = 0.0
        self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self._v = self._target if self._target > self._v else self._v * 0.82
        self._target *= 0.7
        if self._v < 0.01 and self._target < 0.01:
            self._v = 0.0
            self._timer.stop()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.SURFACE_3))
        p.drawRoundedRect(r, rad, rad)
        if self._v > 0.005 and self.isEnabled():
            w = max(r.height(), r.width() * min(1.0, self._v))
            g = QLinearGradient(0, 0, r.width(), 0)
            c0 = QColor(self.color)
            c0.setAlpha(150)
            g.setColorAt(0, c0)
            g.setColorAt(1, self.color)
            p.setBrush(g)
            p.drawRoundedRect(QRectF(0, 0, w, r.height()), rad, rad)


class Card(QFrame):
    def __init__(self, title: str, hint: str = "", icon_name: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        if icon_name:
            ic = QLabel()
            ic.setPixmap(icons.pixmap(icon_name, theme.ACCENT, 18))
            head.addWidget(ic)
        t = QLabel(title)
        t.setObjectName("cardTitle")
        head.addWidget(t)
        head.addStretch(1)
        self.head = head
        outer.addLayout(head)
        if hint:
            h = QLabel(hint)
            h.setObjectName("cardHint")
            h.setWordWrap(True)
            outer.addWidget(h)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        outer.addLayout(self.body)


class StatusDot(QWidget):
    def __init__(self, color: str = theme.FAINT, parent=None):
        super().__init__(parent)
        self.setFixedSize(10, 10)
        self.color = QColor(color)

    def set_color(self, color: str) -> None:
        self.color = QColor(color)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        glow = QColor(self.color)
        glow.setAlpha(60)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(0, 0, 10, 10))
        p.setBrush(self.color)
        p.drawEllipse(QRectF(2.5, 2.5, 5, 5))


def tool_button(icon_name: str, tip: str, checkable: bool = False, color: str = theme.TEXT,
                size: int = 18) -> QToolButton:
    b = QToolButton()
    b.setIcon(icons.icon(icon_name, color, size))
    b.setIconSize(QSize(size, size))
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setAutoRaise(True)
    return b


class AskButton(QPushButton):
    def __init__(self, icon_name: str, title: str, parent=None, compact: bool = False):
        super().__init__(parent)
        self.setObjectName("ask")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(54)
        ic = QLabel()
        ic.setPixmap(icons.pixmap(icon_name, theme.ACCENT, 20))
        t = QLabel(title)
        t.setStyleSheet("font-weight: 600; background: transparent;")
        self.kbd = QLabel()
        self.kbd.setObjectName("kbd")
        for w in (ic, t, self.kbd):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        ic.setStyleSheet("background: transparent;")
        if compact:  # icon over hotkey, the title goes to the tooltip
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.setToolTip(title)
            t.hide()
            lay = QVBoxLayout(self)
            lay.setContentsMargins(8, 7, 8, 7)
            lay.setSpacing(3)
            lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignHCenter)
            lay.addWidget(self.kbd, 0, Qt.AlignmentFlag.AlignHCenter)
            self._compact = True
            return
        self._compact = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(t)
        row = QHBoxLayout()
        row.addWidget(self.kbd)
        row.addStretch(1)
        col.addLayout(row)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(8)
        lay.addWidget(ic)
        lay.addLayout(col, 1)

    def set_hotkey(self, text: str) -> None:
        self.kbd.setText(text)
        self.kbd.setVisible(bool(text))
        if self._compact:  # QPushButton's size hint ignores the child layout
            self.layout().activate()
            self.setFixedWidth(max(54, self.layout().sizeHint().width()))


class Banner(QLabel):
    """A small toast at the bottom of the window, over the content (nothing moves): fades and slides up, hides by
    itself or on a click. An optional action is a link in it («Перезапустить Gemini»)."""

    MAX_W = 430

    def __init__(self, parent: QWidget, anchor=None, margin: int = 14):
        super().__init__(parent)
        self.setObjectName("banner")
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Нажмите, чтобы закрыть")
        self.margin = margin
        self._plain = ""
        self._action = None
        self._link_hit = False
        self.linkActivated.connect(self._on_link)
        self._fx = QGraphicsOpacityEffect(self)
        self._fx.setOpacity(0.0)
        self.setGraphicsEffect(self._fx)
        self._fade = QPropertyAnimation(self._fx, b"opacity", self)
        self._fade.setDuration(170)
        self._slide = QPropertyAnimation(self, b"pos", self)
        self._slide.setDuration(200)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._faded)
        self._leaving = False
        super().hide()
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.dismiss)

    def _target(self):
        p = self.parentWidget()
        room = max(120, p.width() - 2 * self.margin)
        natural = self.fontMetrics().horizontalAdvance(self._plain) + 26  # padding + border
        w = min(room, self.MAX_W, natural)
        self.setFixedWidth(w)
        self.setFixedHeight(self.heightForWidth(w) if self.hasHeightForWidth() else self.sizeHint().height())
        return QPoint((p.width() - w) // 2, p.height() - self.height() - self.margin)

    def reposition(self) -> None:
        if self.isVisible() and not self._leaving:
            self._slide.stop()
            self.move(self._target())

    def show_message(self, text: str, kind: str = "info", timeout: int = 0, action=None) -> None:
        """action = (link text, callback) or None."""
        import html
        was = self.isVisible() and not self._leaving
        self.setProperty("kind", kind)
        self.style().unpolish(self)
        self.style().polish(self)
        self._action = action
        body = html.escape(text)
        self._plain = text
        if action:
            body += f'&nbsp; <a href="act" style="color:{theme.ACCENT}; font-weight:600;">{html.escape(action[0])}</a>'
            self._plain += "  " + action[0]
            timeout = max(timeout, 12000)
        self.setText(body)
        self._leaving = False
        end = self._target()
        self.raise_()
        if was:  # already shown: just the new text, no blinking
            self._fade.stop()
            self._fx.setOpacity(1.0)
            self.move(end)
        else:
            self.move(end.x(), end.y() + 10)
            self.show()
            self._slide.stop()
            self._slide.setStartValue(self.pos())
            self._slide.setEndValue(end)
            self._slide.start()
            self._fade.stop()
            self._fade.setStartValue(self._fx.opacity())
            self._fade.setEndValue(1.0)
            self._fade.start()
        if timeout:
            self._timer.start(timeout)
        else:
            self._timer.stop()

    def dismiss(self) -> None:
        if not self.isVisible() or self._leaving:
            return
        self._leaving = True
        self._timer.stop()
        self._fade.stop()
        self._fade.setStartValue(self._fx.opacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _faded(self) -> None:
        if self._leaving:
            self._leaving = False
            super().hide()

    def hide(self) -> None:  # immediate
        self._timer.stop()
        self._fade.stop()
        self._leaving = False
        self._fx.setOpacity(0.0)
        super().hide()

    def _on_link(self, _href: str) -> None:
        self._link_hit = True
        action, self._action = self._action, None
        self.dismiss()
        if action:
            action[1]()

    def mouseReleaseEvent(self, e) -> None:
        self._link_hit = False
        super().mouseReleaseEvent(e)  # a click on the link fires linkActivated here
        if not self._link_hit:
            self.dismiss()
