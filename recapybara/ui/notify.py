"""Notifications: a styled toast over the window (above the question field, so typing is never covered) and the
session's notification history behind a bell in the status row."""
import html
import time

from PySide6.QtCore import Property, QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap, QTextDocument
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from recapybara.ui import icons, theme
from recapybara.ui.controls import Segmented

# kind -> (color, icon, title)
KINDS = {
    "info": (theme.ACCENT, "info", "Уведомление"),
    "ok": (theme.OK, "check", "Готово"),
    "warn": (theme.WARN, "alert", "Внимание"),
    "error": (theme.ERROR, "error", "Ошибка"),
}


NOTIFY_MODES = {"all": "Все", "quiet": "Без счётчика", "silent": "Только сбои"}
NOTIFY_HINTS = {
    "all": "Уведомления появляются внизу окна, на колокольчике — число новых.",
    "quiet": "Уведомления появляются внизу, но колокольчик не считает новые.",
    "silent": "Ничего не всплывает, кроме серьёзных сбоев (ошибки ассистента, распознавания). "
              "Всё остальное тихо собирается здесь.",
}


def _kind(kind: str) -> tuple[str, str, str]:
    return KINDS.get(kind, KINDS["info"])


def _mix(a: str, b: str, t: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    return QColor(round(ca.red() + (cb.red() - ca.red()) * t), round(ca.green() + (cb.green() - ca.green()) * t),
                  round(ca.blue() + (cb.blue() - ca.blue()) * t))


def _alpha(color: str, a: int) -> QColor:
    c = QColor(color)
    c.setAlpha(a)
    return c


def badge_pixmap(kind: str, d: int = 30, icon_size: int = 16) -> QPixmap:
    """The kind icon in a tinted circle."""
    color, name, _ = _kind(kind)
    ratio = icons.pixmap("x", color, 4).devicePixelRatio()
    pm = QPixmap(round(d * ratio), round(d * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_alpha(color, 46))
    p.drawEllipse(QRectF(0, 0, d, d))
    off = (d - icon_size) / 2
    p.drawPixmap(QRectF(off, off, icon_size, icon_size), icons.pixmap(name, color, icon_size, 2.0),
                 QRectF(0, 0, icon_size * ratio, icon_size * ratio))
    p.end()
    return pm


class Toast(QWidget):
    """A card that slides in above the question field: kind icon, title, text, an optional action button,
    a close cross and a thin line that shows how long it stays (it pauses while the mouse is over it).
    Nothing under it moves. show_message() keeps the old Banner interface."""

    posted = Signal(str, str, object)  # text, kind, action: for the session history
    action_used = Signal(object)  # the action tuple whose button was pressed: its button goes away everywhere

    MAX_W = 460
    SH = 12  # room for the shadow around the card
    PAD = 12

    def __init__(self, parent: QWidget, bottom=None, margin: int = 14):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bottom = bottom  # callable -> y in the parent the card must stay above
        self.margin = margin
        self.mode = "all"     # NOTIFY_MODES
        self._plain = ""
        self._kind = "info"
        self._title = ""
        self._action = None
        self._doc = QTextDocument(self)
        self._doc.setDocumentMargin(0)
        self._opacity = 0.0
        self._hover = ""          # "", "card", "close", "action"
        self._total = 0.0
        self._left = 0.0
        self._last = 0.0
        self._leaving = False
        self._tick = QTimer(self)
        self._tick.setInterval(30)
        self._tick.timeout.connect(self._on_tick)
        self._fade = QPropertyAnimation(self, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.finished.connect(self._faded)
        self._slide = QPropertyAnimation(self, b"pos", self)
        self._slide.setDuration(240)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        super().hide()

    # ---------- animated opacity ----------
    def _get_opacity(self) -> float:
        return self._opacity

    def _set_opacity(self, v: float) -> None:
        self._opacity = v
        self.update()

    opacity = Property(float, _get_opacity, _set_opacity)

    # ---------- public ----------
    def text(self) -> str:
        return self._plain

    def show_message(self, text: str, kind: str = "info", timeout: int = 0, action=None, title: str = "",
                     log: bool = True) -> None:
        """action = (button text, callback) or None. log: keep it in the session history."""
        if self.mode == "silent" and kind != "error":  # «только сбои»: into the history, but nothing pops up
            if log:
                self.posted.emit(text, kind if kind in KINDS else "info", action)
            return
        was = self.isVisible() and not self._leaving
        self._plain, self._kind, self._action = text, kind if kind in KINDS else "info", action
        self._title = title or _kind(self._kind)[2]
        if action:
            timeout = max(timeout, 12000)
        self._total = self._left = float(timeout)
        self._last = time.monotonic()
        self._leaving = False
        end = self._layout()
        self.raise_()
        if was:  # already shown: new content in place, no blinking
            self._fade.stop()
            self._set_opacity(1.0)
            self._slide.stop()
            self.move(end)
        else:
            self.move(end.x(), end.y() + 14)
            self.show()
            self._slide.stop()
            self._slide.setStartValue(self.pos())
            self._slide.setEndValue(end)
            self._slide.start()
            self._fade.stop()
            self._fade.setStartValue(self._opacity)
            self._fade.setEndValue(1.0)
            self._fade.start()
        if timeout:
            self._tick.start()
        else:
            self._tick.stop()
        self.update()
        if log:
            self.posted.emit(text, self._kind, action)

    def reposition(self) -> None:
        if self.isVisible() and not self._leaving:
            self._slide.stop()
            self.move(self._layout())

    def dismiss(self) -> None:
        if not self.isVisible() or self._leaving:
            return
        self._leaving = True
        self._tick.stop()
        self._fade.stop()
        self._fade.setStartValue(self._opacity)
        self._fade.setEndValue(0.0)
        self._fade.start()

    def hide(self) -> None:  # immediate
        self._tick.stop()
        self._fade.stop()
        self._leaving = False
        self._opacity = 0.0
        super().hide()

    # ---------- geometry ----------
    def _fonts(self) -> tuple[QFont, QFont]:
        title = QFont(self.font())
        title.setPointSizeF(max(7.5, self.font().pointSizeF() - 1.5))
        title.setWeight(QFont.Weight.DemiBold)
        title.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)
        action = QFont(self.font())
        action.setPointSizeF(max(8.0, self.font().pointSizeF() - 0.5))
        action.setWeight(QFont.Weight.DemiBold)
        return title, action

    def _layout(self) -> QPoint:
        p = self.parentWidget()
        title_f, action_f = self._fonts()
        self._doc.setDefaultFont(self.font())
        self._doc.setHtml(f'<div style="color:{theme.TEXT}; line-height:120%;">{html.escape(self._plain)}</div>')
        text_x = self.PAD + 4 + 30 + 12
        right = 32
        room = max(220, p.width() - 2 * self.margin) - 2 * self.SH
        card_w = int(min(room, self.MAX_W))  # one width for every card: they read as one calm system
        text_w = card_w - text_x - right
        self._doc.setTextWidth(text_w)
        th = QFontMetrics(title_f).height()
        y = self.PAD
        self._r_title = QRectF(text_x, y, text_w, th)
        y += th + 2
        self._r_text = QRectF(text_x, y, text_w, self._doc.size().height())
        y += self._doc.size().height()
        if self._action:
            aw = QFontMetrics(action_f).horizontalAdvance(self._action[0]) + 26
            self._r_action = QRectF(text_x, y + 8, min(aw, text_w), 26)
            y = self._r_action.bottom()
        else:
            self._r_action = QRectF()
        card_h = int(max(self.PAD * 2 + 30, y + self.PAD + 3))
        self._card = QRectF(self.SH, self.SH - 3, card_w, card_h)
        self._r_close = QRectF(card_w - 28, 8, 20, 20)
        self.setFixedSize(card_w + 2 * self.SH, card_h + 2 * self.SH)
        limit = self.bottom() if callable(self.bottom) else p.height() - self.margin
        return QPoint((p.width() - self.width()) // 2, int(limit - self.height() + self.SH - 2))

    # ---------- painting ----------
    def paintEvent(self, e) -> None:
        if not self._plain:
            return
        color, _icon, _title = _kind(self._kind)
        title_f, action_f = self._fonts()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._opacity)
        card = self._card
        # soft shadow
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(self.SH, 0, -2):
            p.setBrush(QColor(0, 0, 0, int(26 * (1 - i / self.SH) ** 1.6) + 2))
            p.drawRoundedRect(card.adjusted(-i, -i + 3, i, i + 3), 12 + i, 12 + i)
        # card, tinted with the kind colour
        path = QPainterPath()
        path.addRoundedRect(card, 12, 12)
        bg = _mix(theme.SURFACE_2, color, 0.07 if self._hover == "" else 0.10)
        p.fillPath(path, bg)
        p.setPen(QPen(_alpha(color, 110), 1))
        p.drawPath(path)
        p.save()
        p.setClipPath(path)
        p.translate(card.topLeft())
        # accent stripe on the left
        p.fillRect(QRectF(0, 0, 4, card.height()), QColor(color))
        # icon
        p.drawPixmap(QPoint(self.PAD + 4, self.PAD), badge_pixmap(self._kind))
        # title + text
        p.setFont(title_f)
        p.setPen(QColor(color))
        p.drawText(self._r_title, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title.upper())
        p.save()
        p.translate(self._r_text.topLeft())
        self._doc.drawContents(p)
        p.restore()
        # action button
        if self._action:
            a = self._r_action
            p.setPen(QPen(_alpha(color, 150), 1))
            p.setBrush(_alpha(color, 70 if self._hover == "action" else 38))
            p.drawRoundedRect(a, 13, 13)
            p.setFont(action_f)
            p.setPen(QColor(theme.TEXT if self._hover == "action" else color))
            p.drawText(a, Qt.AlignmentFlag.AlignCenter, self._action[0])
        # close cross
        c = self._r_close
        if self._hover == "close":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(theme.TEXT, 22))
            p.drawEllipse(c)
        pen = QPen(QColor(theme.TEXT if self._hover == "close" else theme.MUTED), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        k = 5
        p.drawLine(c.center().x() - k, c.center().y() - k, c.center().x() + k, c.center().y() + k)
        p.drawLine(c.center().x() + k, c.center().y() - k, c.center().x() - k, c.center().y() + k)
        # time left: a thin line along the bottom
        if self._total > 0:
            frac = max(0.0, self._left / self._total)
            p.fillRect(QRectF(0, card.height() - 3, card.width(), 3), _alpha(color, 30))
            p.fillRect(QRectF(0, card.height() - 3, card.width() * frac, 3), _alpha(color, 190))
        p.restore()
        p.end()

    # ---------- timing ----------
    def _on_tick(self) -> None:
        now = time.monotonic()
        if not self._hover:
            self._left -= (now - self._last) * 1000
        self._last = now
        if self._left <= 0:
            self.dismiss()
        self.update()

    def _faded(self) -> None:
        if self._leaving:
            self._leaving = False
            super().hide()

    # ---------- mouse ----------
    def _part(self, pos) -> str:
        if not hasattr(self, "_card") or not self._card.contains(pos):
            return ""
        local = pos - self._card.topLeft()
        if self._r_close.contains(local):
            return "close"
        if self._action and self._r_action.contains(local):
            return "action"
        return "card"

    def mouseMoveEvent(self, e) -> None:
        part = self._part(e.position())
        if part != self._hover:
            self._hover = part
            self.setToolTip("Закрыть" if part == "close" else "")  # no hint over the card itself
            self.update()

    def leaveEvent(self, e) -> None:
        self._hover = ""
        self.update()

    def mousePressEvent(self, e) -> None:
        e.accept()

    def mouseReleaseEvent(self, e) -> None:
        part = self._part(e.position())
        if not part:
            return
        action, self._action = (self._action, None) if part == "action" else (None, self._action)
        self.dismiss()
        if action:
            self.action_used.emit(action)
            action[1]()


class BellButton(QToolButton):
    """The bell in the status row: a badge with the number of notifications not seen yet."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIcon(icons.icon("bell", theme.MUTED, 16))
        self.setIconSize(QSize(16, 16))
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(30, 26)
        self.unread = 0
        self.worst = "info"
        self.mode = "all"
        self._tip()

    def _tip(self) -> None:
        tip = "Уведомления сессии"
        if self.mode != "all":
            tip += f" · {NOTIFY_MODES[self.mode]}"
        self.setToolTip(tip + (f" · новых: {self.unread}" if self.unread else ""))

    def _refresh_icon(self) -> None:
        name = "bell_off" if self.mode == "silent" else "bell"
        self.setIcon(icons.icon(name, theme.TEXT if self.unread else theme.MUTED, 16))

    def set_unread(self, n: int, worst: str = "info") -> None:
        self.unread, self.worst = n, worst
        self._refresh_icon()
        self._tip()
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in NOTIFY_MODES else "all"
        self._refresh_icon()
        self._tip()
        self.update()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if not self.unread:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        text = str(self.unread) if self.unread < 10 else "9+"
        f = QFont(self.font())
        f.setPointSizeF(7)
        f.setWeight(QFont.Weight.Bold)
        p.setFont(f)
        w = max(14, QFontMetrics(f).horizontalAdvance(text) + 7)
        r = QRectF(self.width() - w - 1, 1, w, 14)
        p.setPen(QPen(QColor(theme.SURFACE), 2))
        p.setBrush(QColor(_kind(self.worst)[0]))
        p.drawRoundedRect(r, 7, 7)
        p.setPen(QColor("#10131a"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class LogoBell(QToolButton):
    """The app logo that doubles as the notifications button: a small bell chip in its lower corner and a counter
    of new notifications in the upper one. Costs the header almost no width (the level bars keep their length)."""

    LOGO = 30

    def __init__(self, logo: QPixmap, parent=None):
        super().__init__(parent)
        self.logo = logo
        self.setAutoRaise(True)
        self.setFixedSize(self.LOGO + 7, self.LOGO + 6)
        self.unread = 0
        self.worst = "info"
        self.mode = "all"
        self.active = False  # in a session; on the setup page it is just the logo
        self._hover = False
        self.set_active(False)

    def set_active(self, on: bool) -> None:
        self.active = on
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        self.setEnabled(True)
        self._tip()
        self.update()

    def _tip(self) -> None:
        if not self.active:
            self.setToolTip("")
            return
        tip = "Уведомления сессии"
        if self.mode != "all":
            tip += f" · {NOTIFY_MODES[self.mode]}"
        self.setToolTip(tip + (f" · новых: {self.unread}" if self.unread else ""))

    def set_unread(self, n: int, worst: str = "info") -> None:
        self.unread, self.worst = n, worst
        self._tip()
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in NOTIFY_MODES else "all"
        self._tip()
        self.update()

    def enterEvent(self, e) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, e) -> None:
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        if self.active:
            super().mouseReleaseEvent(e)
        else:
            e.ignore()

    def mousePressEvent(self, e) -> None:
        if self.active:
            super().mousePressEvent(e)
        else:
            e.ignore()  # on the setup page the logo is part of the draggable header

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        L = self.LOGO
        top = self.height() - L - 1
        if self.active and (self._hover or self.isDown()):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(theme.TEXT, 18 if not self.isDown() else 30))
            p.drawRoundedRect(QRectF(0, top - 2, L + 4, L + 4), 9, 9)
        p.drawPixmap(QRectF(1, top, L, L), self.logo, QRectF(self.logo.rect()))
        if self.active:
            # bell chip in the lower right corner
            d = 17
            c = QRectF(self.width() - d, self.height() - d, d, d)
            p.setPen(QPen(QColor(theme.BG), 2))
            p.setBrush(QColor(theme.SURFACE_3 if not self._hover else theme.BORDER_STRONG))
            p.drawEllipse(c.adjusted(1, 1, -1, -1))
            name = "bell_off" if self.mode == "silent" else "bell"
            color = theme.TEXT if (self._hover or self.unread) else theme.MUTED
            s = 10
            p.drawPixmap(QRectF(c.center().x() - s / 2, c.center().y() - s / 2, s, s), icons.pixmap(name, color, s, 2.2),
                         QRectF(icons.pixmap(name, color, s, 2.2).rect()))
            # counter in the upper right corner
            if self.unread:
                text = str(self.unread) if self.unread < 10 else "9+"
                f = QFont(self.font())
                f.setPointSizeF(7)
                f.setWeight(QFont.Weight.Bold)
                p.setFont(f)
                w = max(15, QFontMetrics(f).horizontalAdvance(text) + 8)
                r = QRectF(self.width() - w, 0, w, 15)
                p.setPen(QPen(QColor(theme.BG), 2))
                p.setBrush(QColor(_kind(self.worst)[0]))
                p.drawRoundedRect(r, 7.5, 7.5)
                p.setPen(QColor("#10131a"))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class _Row(QFrame):
    """One notification in the history list."""

    def __init__(self, entry: dict, on_action, parent=None):
        super().__init__(parent)
        self.kind = entry["kind"]
        color, _icon, title = _kind(self.kind)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 10, 9)
        lay.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(badge_pixmap(self.kind, 26, 14))
        ic.setFixedSize(26, 26)
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        t = QLabel(title.upper())
        t.setStyleSheet(f"color: {color}; font-size: 8pt; font-weight: 600; letter-spacing: 0.4px; "
                        "background: transparent;")
        top.addWidget(t)
        if entry.get("count", 1) > 1:
            n = QLabel(f"×{entry['count']}")
            n.setStyleSheet(f"color: {theme.MUTED}; background: {theme.SURFACE_3}; border-radius: 6px; "
                            "padding: 0px 5px; font-size: 8pt;")
            top.addWidget(n)
        top.addStretch(1)
        when = QLabel(time.strftime("%H:%M:%S", time.localtime(entry["t"])))
        when.setStyleSheet(f"color: {theme.FAINT}; font-size: 8.5pt; background: transparent;")
        top.addWidget(when)
        col.addLayout(top)
        body = QLabel(entry["text"])
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(f"color: {theme.TEXT}; background: transparent;")
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(body)
        if entry.get("action"):
            b = QPushButton(entry["action"][0])
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"QPushButton {{ color: {color}; background: {_alpha(color, 38).name(QColor.NameFormat.HexArgb)};"
                            f" border: 1px solid {_alpha(color, 140).name(QColor.NameFormat.HexArgb)};"
                            " border-radius: 11px; padding: 2px 12px; font-size: 9pt; font-weight: 600; }}"
                            f"QPushButton:hover {{ color: {theme.TEXT};"
                            f" background: {_alpha(color, 80).name(QColor.NameFormat.HexArgb)}; }}")
            b.clicked.connect(lambda: on_action(entry["action"]))
            ar = QHBoxLayout()
            ar.setContentsMargins(0, 4, 0, 0)
            ar.addWidget(b)
            ar.addStretch(1)
            col.addLayout(ar)
        lay.addLayout(col, 1)

    def paintEvent(self, e) -> None:
        color = _kind(self.kind)[0]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.fillPath(path, _mix(theme.SURFACE_2, color, 0.05))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawPath(path)
        p.setClipPath(path)
        p.fillRect(QRectF(0, 0, 3, self.height()), QColor(color))
        p.end()


class NotifyPopup(QWidget):
    """The session's notifications, newest first, with their action buttons still working."""

    cleared = Signal()
    mode_changed = Signal(str)
    action_used = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.hidden_at = 0.0
        self.setFixedWidth(400)
        card = QFrame()
        card.setObjectName("notifCard")
        card.setStyleSheet(f"QFrame#notifCard {{ background: {theme.SURFACE}; border: 1px solid "
                           f"{theme.BORDER_STRONG}; border-radius: 14px; }}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        b = QVBoxLayout(card)
        b.setContentsMargins(14, 12, 10, 12)
        b.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        bell = QLabel()
        bell.setPixmap(icons.pixmap("bell", theme.ACCENT, 17))
        head.addWidget(bell)
        title = QLabel("Уведомления сессии")
        title.setObjectName("cardTitle")
        head.addWidget(title)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {theme.MUTED}; background: {theme.SURFACE_3}; border-radius: 8px; "
                                 "padding: 1px 7px; font-size: 8.5pt;")
        head.addWidget(self.count)
        head.addStretch(1)
        self.clear_btn = QPushButton("Очистить")
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.setStyleSheet(f"QPushButton {{ color: {theme.MUTED}; background: transparent; border: none;"
                                     " padding: 3px 8px; border-radius: 6px; }}"
                                     f"QPushButton:hover {{ color: {theme.TEXT}; background: {theme.SURFACE_3}; }}")
        self.clear_btn.clicked.connect(self._clear)
        head.addWidget(self.clear_btn)
        b.addLayout(head)
        # how loud: all / no counter / only failures
        mode_box = QFrame()
        mode_box.setObjectName("notifMode")
        mode_box.setStyleSheet(f"QFrame#notifMode {{ background: {theme.BG}; border-radius: 10px; }}")
        ml = QVBoxLayout(mode_box)
        ml.setContentsMargins(10, 8, 10, 8)
        ml.setSpacing(5)
        self.mode = Segmented(NOTIFY_MODES)
        self.mode.setToolTip("«Без счётчика» — уведомления внизу остаются, но цифры на колокольчике нет.\n"
                             "«Только сбои» — всплывают только серьёзные ошибки")
        self.mode_hint = QLabel()
        self.mode_hint.setObjectName("faint")
        self.mode_hint.setWordWrap(True)
        ml.addWidget(self.mode)
        ml.addWidget(self.mode_hint)
        self.mode.changed.connect(self._on_mode)
        mode_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.mode.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        b.addWidget(mode_box)
        b.addSpacing(2)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.list = QWidget()
        self.rows = QVBoxLayout(self.list)
        self.rows.setContentsMargins(0, 0, 4, 0)
        self.rows.setSpacing(7)
        self.scroll.setWidget(self.list)
        b.addWidget(self.scroll)
        b.addStretch(1)  # any spare height goes below the list, never into the switch
        self._entries: list = []

    def fill(self, entries: list) -> None:
        self._entries = entries
        while self.rows.count():
            item = self.rows.takeAt(0)
            w = item.widget()
            if w:  # gone right now, not «later»: otherwise the old rows still count in the new height
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.count.setText(str(len(entries)))
        self.count.setVisible(bool(entries))
        self.clear_btn.setVisible(bool(entries))
        if not entries:
            empty = QWidget()
            el = QVBoxLayout(empty)
            el.setContentsMargins(0, 18, 0, 18)
            el.setSpacing(6)
            ic = QLabel()
            ic.setPixmap(badge_pixmap("info", 40, 20))
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t = QLabel("Пока тихо")
            t.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t.setStyleSheet("font-weight: 600;")
            h = QLabel("Здесь соберутся все уведомления этой сессии:\nошибки, смена ключей, сохранённые PDF.")
            h.setAlignment(Qt.AlignmentFlag.AlignCenter)
            h.setObjectName("faint")
            for w in (ic, t, h):
                el.addWidget(w)
            self.rows.addWidget(empty)
        for entry in reversed(entries):
            self.rows.addWidget(_Row(entry, self._run))
        self.rows.addStretch(1)
        self._fit()
        QTimer.singleShot(0, self._fit)  # new rows know their real height only once they are polished and shown

    def _fit(self) -> None:
        """Height from the contents every time (rows added, cleared, another mode hint): a popup does not shrink
        by itself, and the spare height used to stretch the mode switch and the empty state."""
        self.list.setFixedWidth(self.width() - 24 - 4)
        lay = self.rows
        lay.invalidate()
        lay.activate()
        w = self.list.width()
        h = lay.totalHeightForWidth(w) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        self.scroll.setFixedHeight(min(380, max(60, h)))
        hw = self.mode_hint.width() if self.mode_hint.width() > 100 else self.width() - 24 - 20
        self.mode_hint.setMinimumHeight(0)  # a fixed height would cap heightForWidth at the old value
        self.mode_hint.setMaximumHeight(16777215)
        self.mode_hint.setFixedHeight(self.mode_hint.heightForWidth(hw))  # 2 or 3 lines, known right away
        for box in (self.mode_hint.parentWidget(), self.findChild(QFrame, "notifCard")):
            if box is not None and box.layout() is not None:  # nested layouts keep their own cached size
                box.layout().invalidate()
                box.layout().activate()
        outer = self.layout()
        outer.invalidate()
        outer.activate()
        total = outer.totalHeightForWidth(self.width()) if outer.hasHeightForWidth() else outer.totalSizeHint().height()
        self.setFixedHeight(total)

    def set_mode(self, mode: str) -> None:
        self.mode.blockSignals(True)
        self.mode.set_value(mode)
        self.mode.blockSignals(False)
        self.mode_hint.setText(NOTIFY_HINTS.get(mode, ""))

    def _on_mode(self) -> None:
        mode = self.mode.value() or "all"
        self.mode_hint.setText(NOTIFY_HINTS[mode])
        self._fit()
        QTimer.singleShot(0, self._fit)  # the wrapped hint gets its new height only after a relayout
        self.mode_changed.emit(mode)

    def _run(self, action) -> None:
        if not action:
            return
        self.hide()
        self.action_used.emit(action)
        action[1]()

    def _clear(self) -> None:
        self.cleared.emit()
        self.fill([])
        self.update()

    def show_under(self, anchor: QWidget) -> None:
        """Under the bell, left edges aligned with the window's content (the bell sits next to the logo)."""
        win = anchor.window()
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
        left = win.mapToGlobal(QPoint(8, 0)).x()
        screen = anchor.screen().availableGeometry()
        x = max(screen.left() + 4, min(left, screen.right() - self.width() - 4))
        y = min(pos.y(), screen.bottom() - self.height() - 4)
        self.move(x, y)
        self.show()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.hidden_at = time.monotonic()
