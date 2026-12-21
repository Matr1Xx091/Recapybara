"""Recognition order: Gemini Live, Groq and the PC as cards that are dragged into the wanted order and switched on
or off. The first card that works right now recognises the speech; the ones below take over when it cannot.
Used in the settings and in the recognition switcher of the session window."""
from itertools import permutations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from recapybara.core.settings import STT_ENGINES
from recapybara.ui import icons, theme
from recapybara.ui.controls import ElidedLabel, HintLabel, ToggleSwitch, tool_button

TITLES = {"gemini": "Gemini Live", "groq": "Groq", "local": "Этот ПК"}
SUBS = {
    "gemini": "Transcribe Live 1 · текст пишется на лету",
    "groq": "Whisper в облаке · бесплатный лимит",
    "local": "Whisper на компьютере · без интернета",
}
_SHORT = {"gemini": "Gemini Live", "groq": "Groq", "local": "ПК"}
ROW_H = 46
GAP = 6


def chain_hint(chain: list[str]) -> str:
    """What the chosen order does, in words."""
    if len(chain) == 1:
        return {
            "gemini": "Только Gemini Live: текст пишется, пока человек говорит. Если Gemini недоступен, речь не "
                      "распознаётся, пока он не вернётся.",
            "groq": "Только Groq. Если бесплатный лимит закончится, фразы ждут, пока он восстановится.",
            "local": "Только Whisper на этом компьютере, без интернета.",
        }[chain[0]]
    text = f"Распознаёт {_SHORT[chain[0]]}; если он недоступен — {_SHORT[chain[1]]}"
    if len(chain) > 2:
        text += f", потом {_SHORT[chain[2]]}"
    text += ". Когда способ выше снова работает, программа сама к нему возвращается."
    if "local" in chain[:-1]:
        below = [_SHORT[e] for e in chain[chain.index("local") + 1:]]
        verb = "подключается" if len(below) == 1 else "подключаются"
        text += f" ПК работает всегда, поэтому {' и '.join(below)} {verb}, только пока грузится его модель."
    return text


def pinned_hint(key: str) -> str:
    return (f"Выбран вручную: {_SHORT[key]}. Звук идёт в него, пока он работает; если не сможет — подхватит "
            "следующий по порядку. Нажмите на булавку ещё раз, чтобы вернуться к порядку.")


ALL_HINTS = [chain_hint(list(p)) for n in (1, 2, 3) for p in permutations(STT_ENGINES, n)] + \
    [pinned_hint(k) for k in STT_ENGINES]


class ChainHint(HintLabel):
    """The hint under the order. Always as tall as the longest possible text, so the card never jumps when the
    order changes."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    def _height(self) -> int:
        w = self.width() if self.width() > 50 else 300
        if self._probe is None:
            self._probe = QLabel()
            self._probe.setObjectName("faint")
            self._probe.setWordWrap(True)
        self._probe.setFont(self.font())
        best = 0
        for t in ALL_HINTS:
            self._probe.setText(t)
            best = max(best, self._probe.heightForWidth(w))
        return best

    _probe = None


class _Row(QFrame):
    def __init__(self, key: str, owner: "EngineOrder"):
        super().__init__(owner)
        self.key, self.owner = key, owner
        self.setObjectName("engRow")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Перетащите, чтобы поменять порядок")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 5, 10, 5)
        lay.setSpacing(8)
        self.grip = QLabel()
        self.grip.setPixmap(icons.pixmap("grip", theme.FAINT, 14, stroke=3))
        self.rank = QLabel()
        self.rank.setFixedSize(20, 20)
        self.rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel(TITLES[key])
        self.sub = ElidedLabel(min_chars=10)
        self.sub.setText(SUBS[key])
        col = QVBoxLayout()
        col.setSpacing(0)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.title)
        col.addWidget(self.sub)
        self.status = QLabel()
        self.status.hide()
        self.pin = tool_button("pin", "Слушать этим способом прямо сейчас (ещё раз — снова по порядку)", True,
                               theme.MUTED, 15)
        self.pin.setFixedSize(26, 26)
        self.pin.setVisible(owner.pinnable)
        self.pin.clicked.connect(lambda on: owner._pin_clicked(self, on))
        self.switch = ToggleSwitch(True)
        self.switch.setToolTip("Включить или выключить этот способ")
        self.switch.toggled.connect(lambda on: owner._toggled(self, on))
        for w in (self.grip, self.rank, self.title, self.sub, self.status):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.grip, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.rank, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(col, 1)
        lay.addWidget(self.status, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.pin, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self._base = ("", theme.MUTED)
        self.anim = QPropertyAnimation(self, b"pos", self)
        self.anim.setDuration(150)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.style_as(1, False)

    def style_as(self, rank: int, dragging: bool, pinned: bool = False) -> None:
        """rank 0: switched off; pinned: picked by hand in the session window."""
        on = rank > 0
        border = theme.ACCENT if dragging or pinned else theme.BORDER
        bg = theme.SURFACE_3 if dragging else theme.ACCENT_SOFT if pinned else (theme.SURFACE_2 if on else theme.SURFACE)
        self.pin.setIcon(icons.icon("pin", "#ffffff" if pinned else theme.MUTED, 15))
        self.pin.setStyleSheet(
            f"QToolButton {{ border-radius: 7px; background: {theme.ACCENT if pinned else 'transparent'}; }}"
            f"QToolButton:hover {{ background: {theme.ACCENT_HOVER if pinned else theme.SURFACE_3}; }}")
        self.setStyleSheet(f"QFrame#engRow {{ background: {bg}; border: 1px solid {border}; border-radius: 9px; }}")
        self.rank.setText(str(rank) if on else "–")
        self.rank.setStyleSheet(
            f"background: {theme.ACCENT_SOFT}; color: {theme.ACCENT_HOVER}; border-radius: 10px; font-weight: 700;"
            " font-size: 9pt;" if on else
            f"background: transparent; color: {theme.FAINT}; border: 1px solid {theme.BORDER}; border-radius: 10px;")
        self.title.setStyleSheet(f"font-weight: 600; color: {theme.TEXT if on else theme.MUTED};"
                                 " background: transparent;")
        self.sub.setStyleSheet(f"color: {theme.MUTED if on else theme.FAINT}; font-size: 8.5pt;"
                               " background: transparent;")

    def set_status(self, text: str, color: str) -> None:
        self._base = (text, color)
        self._show_status(text, color)

    def flash(self, text: str) -> None:
        """A short warning in place of the status, then the status comes back."""
        self._show_status(text, theme.WARN)
        QTimer.singleShot(2500, lambda: self._show_status(*self._base))

    def _show_status(self, text: str, color: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color}; border: 1px solid {color}; border-radius: 8px; padding: 0 6px;"
                                  " font-size: 8.5pt; background: transparent;")
        self.status.setVisible(bool(text))

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.owner._press(self, e.globalPosition().toPoint().y())

    def mouseMoveEvent(self, e) -> None:
        self.owner._move(e.globalPosition().toPoint().y())

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.owner._release()


class EngineOrder(QWidget):
    """changed(): the order or a switch changed (read order() / off() / chain())."""

    changed = Signal()
    pinned = Signal(str)  # a way picked by hand ("" — back to the order); only with pinnable

    def __init__(self, parent=None, pinnable: bool = False):
        super().__init__(parent)
        self.pinnable = pinnable
        self.pinned_key = ""
        self.rows = {k: _Row(k, self) for k in STT_ENGINES}
        self._order = list(STT_ENGINES)
        self._drag = None  # (row, press y, row y at press, order at press)
        self._moved = False
        self.setFixedHeight(len(self.rows) * ROW_H + (len(self.rows) - 1) * GAP)

    def sizeHint(self) -> QSize:
        return QSize(320, self.height())

    # ---------- state ----------
    def set_state(self, order: list[str], off: list[str]) -> None:
        self._order = [k for k in order if k in self.rows] + [k for k in self.rows if k not in order]
        for k, row in self.rows.items():
            row.switch.blockSignals(True)
            row.switch.setChecked(k not in off)
            row.switch._pos = 1.0 if k not in off else 0.0
            row.switch.update()
            row.switch.blockSignals(False)
        self._restyle()
        self._place(animate=False)

    def order(self) -> list[str]:
        return list(self._order)

    def off(self) -> list[str]:
        return [k for k in self._order if not self.rows[k].switch.isChecked()]

    def chain(self) -> list[str]:
        return [k for k in self._order if self.rows[k].switch.isChecked()]

    def set_pinned(self, key: str) -> None:
        self.pinned_key = key if key in self.rows else ""
        for k, row in self.rows.items():
            row.pin.setChecked(k == self.pinned_key)
        self._restyle()

    def _pin_clicked(self, row: _Row, on: bool) -> None:
        # a switched-off way may be picked too: for now only, the order in the settings stays as it is
        self.set_pinned(row.key if on else "")
        self.pinned.emit(self.pinned_key)

    def set_status(self, key: str, text: str = "", color: str = theme.MUTED) -> None:
        self.rows[key].set_status(text, color)

    def set_sub(self, key: str, text: str) -> None:
        self.rows[key].sub.setText(text)

    # ---------- layout ----------
    def _slot(self, i: int) -> QPoint:
        return QPoint(0, i * (ROW_H + GAP))

    def _place(self, animate: bool = True, skip=None) -> None:
        for i, k in enumerate(self._order):
            row = self.rows[k]
            if row is skip:
                continue
            row.resize(self.width(), ROW_H)
            target = self._slot(i)
            if animate and row.isVisible():
                running = row.anim.state() == QPropertyAnimation.State.Running
                if row.pos() != target and not (running and row.anim.endValue() == target):
                    row.anim.stop()
                    row.anim.setStartValue(row.pos())
                    row.anim.setEndValue(target)
                    row.anim.start()
            else:
                row.anim.stop()
                row.move(target)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        for row in self.rows.values():
            row.resize(self.width(), ROW_H)
        self._place(animate=False, skip=self._drag[0] if self._drag and self._moved else None)

    def _restyle(self) -> None:
        rank = 0
        for k in self._order:
            row = self.rows[k]
            on = row.switch.isChecked()
            rank += on
            row.style_as(rank if on else 0, bool(self._drag and self._moved and self._drag[0] is row),
                         k == self.pinned_key)

    # ---------- switches ----------
    def _toggled(self, row: _Row, on: bool) -> None:
        if not on and row.key == self.pinned_key:  # the way picked by hand is switched off: back to the order
            self.set_pinned("")
            self.pinned.emit("")
        if not on and not self.chain():  # at least one way must stay on
            row.switch.blockSignals(True)
            row.switch.setChecked(True)
            row.switch.blockSignals(False)
            row.switch._animate(True)  # the knob slides back
            row.flash("нужен хотя бы один")
            return
        self._restyle()
        self.changed.emit()

    # ---------- dragging ----------
    def _press(self, row: _Row, y: int) -> None:
        self._drag = (row, y, row.y(), list(self._order))
        self._moved = False

    def _move(self, y: int) -> None:
        if not self._drag:
            return
        row, y0, row_y0, _ = self._drag
        if not self._moved:
            if abs(y - y0) < 4:
                return
            self._moved = True
            row.anim.stop()
            row.raise_()
            row.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._restyle()
        top = max(0, min(self.height() - ROW_H, row_y0 + y - y0))
        row.move(0, top)
        index = max(0, min(len(self._order) - 1, round(top / (ROW_H + GAP))))
        if self._order.index(row.key) != index:
            self._order.remove(row.key)
            self._order.insert(index, row.key)
            self._restyle()
            self._place(skip=row)

    def _release(self) -> None:
        if not self._drag:
            return
        row, _y0, _ry, before = self._drag
        moved = self._moved
        self._drag, self._moved = None, False
        row.setCursor(Qt.CursorShape.OpenHandCursor)
        self._restyle()
        if moved:
            self._place()
            if self._order != before:
                self.changed.emit()
