from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
                               QSizePolicy, QSplitter, QVBoxLayout, QWidget)

from recapybara.core.settings import MINUTE_CHOICES
from recapybara.ui import icons, theme
from recapybara.ui.answer_view import AnswerView
from recapybara.ui.controls import AskButton, ElidedLabel, StatusDot, tool_button
from recapybara.ui.transcript_view import TranscriptView

PLACEHOLDER = ("<b>Спросите {ai}</b><br>"
               "<kbd>{speech}</kbd> по речи &nbsp; <kbd>{screen}</kbd> по экрану &nbsp; <kbd>{both}</kbd> по речи и экрану"
               "<br>или напишите вопрос в поле выше"
               "<br><kbd>{snap}</kbd> сохранит скрин в контекст без ответа")
THUMBS_SHOWN = 6


# a screenshot taken for an answer: colour and icons of its button («По экрану» / «Речь + экран»)
SHOT_KINDS = {"По экрану": ("#ffcc66", ("monitor",)), "Речь + экран": ("#5fe0a0", ("mic", "monitor"))}


def shot_color(ask: str) -> str:
    return SHOT_KINDS.get(ask, SHOT_KINDS["По экрану"])[0] if ask else theme.ACCENT


def _shot_pixmap(thumb, ask: str, state: str):
    """A screenshot taken for an answer gets a coloured band on the left with the icons of its button: a screen for
    «По экрану», a microphone over a screen for «Речь + экран». Grey while it is not going with the next question.
    A saved «Скрин в контекст» stays a plain picture."""
    if not ask:
        return thumb
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPixmap
    from recapybara.ui import icons
    color, names = SHOT_KINDS.get(ask, SHOT_KINDS["По экрану"])
    ratio = QGuiApplication.instance().devicePixelRatio() or 1.0  # sharp icons on a scaled screen
    tr = thumb.devicePixelRatio() or 1.0
    w, h = thumb.width() / tr, thumb.height() / tr
    band = 20
    pm = QPixmap(int((w + band) * ratio), int(h * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(0, 0, band + 4, h, 3, 3)
    p.fillPath(path, QColor(color if state == "pending" else "#5d6270"))
    p.drawPixmap(QRectF(band, 0, w, h), thumb, QRectF(thumb.rect()))
    ink = "#111318" if state == "pending" else "#d5d8de"
    if len(names) == 1:
        ic = 15
        p.drawPixmap(QRectF((band - ic) / 2, (h - ic) / 2, ic, ic), icons.pixmap(names[0], ink, ic, 2.3),
                     QRectF(0, 0, ic * ratio, ic * ratio))
    else:
        ic = 12
        gap = 1
        top = (h - 2 * ic - gap) / 2
        for k, name in enumerate(names):
            p.drawPixmap(QRectF((band - ic) / 2, top + k * (ic + gap), ic, ic), icons.pixmap(name, ink, ic, 2.4),
                         QRectF(0, 0, ic * ratio, ic * ratio))
    p.end()
    return pm


class ShotThumb(QLabel):
    """Context screenshot thumbnail. A click switches it: chosen (goes with the next question) ⇄ not chosen;
    an already seen one is chosen again."""

    clicked = Signal()
    opened = Signal()  # double click: look at the screenshot large

    def __init__(self, can_open: bool = False, parent=None):
        super().__init__(parent)
        self.can_open = can_open

    def mousePressEvent(self, e) -> None:
        # a click switches the screenshot at once; if it turns out to be a double click, the program puts the
        # switch back (MainWindow.open_shot), so there is no waiting for a possible second click
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def mouseDoubleClickEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.can_open:
            self.opened.emit()


class ThumbStrip(QScrollArea):
    """A row of thumbnails that scrolls sideways (mouse wheel or the arrows) when there are many."""

    overflow = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        inner = QWidget()
        self.row = QHBoxLayout(inner)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(4)
        self.row.addStretch(1)
        self.setWidget(inner)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(34)
        self._stick = False
        self.horizontalScrollBar().rangeChanged.connect(self._on_range)

    def _on_range(self, _lo: int, hi: int) -> None:
        self.overflow.emit(hi > 0)
        if self._stick:  # a new screenshot arrived: keep the newest one in sight
            self.horizontalScrollBar().setValue(hi)

    def wheelEvent(self, e) -> None:
        d = e.angleDelta().y() or e.angleDelta().x()
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - d // 2)
        e.accept()

    def step(self, direction: int) -> None:
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() + direction * 120)

    def to_end(self) -> None:
        """Scrolls to the newest thumbnail. The width grows only once the new thumbnail is laid out, so the strip
        follows every range change for a moment instead of scrolling once too early."""
        self._stick = True
        bar = self.horizontalScrollBar()
        for ms in (0, 60, 200):
            QTimer.singleShot(ms, lambda: bar.setValue(bar.maximum()))
        QTimer.singleShot(400, lambda: setattr(self, "_stick", False))


class MinutesBox(QComboBox):
    """How many last minutes of the transcript go to Claude; 0 = all of it."""

    valueChanged = Signal(int)

    def __init__(self, minutes: int, parent=None):
        super().__init__(parent)
        for m in MINUTE_CHOICES:
            self.addItem("всё" if m == 0 else f"{m} мин", m)
        self.setItemData(self.count() - 1, "Весь транскрипт с начала записи", Qt.ItemDataRole.ToolTipRole)
        self.setFixedWidth(88)
        self.setMaxVisibleItems(len(MINUTE_CHOICES))
        self.setToolTip("Сколько последних минут транскрипта отправлять ассистенту вместе с вопросом.\n"
                        "«всё» — весь транскрипт с начала записи")
        self.setValue(minutes)
        self.currentIndexChanged.connect(lambda _i: self.valueChanged.emit(self.value()))

    def value(self) -> int:
        return int(self.currentData() or 0)

    def setValue(self, minutes: int) -> None:
        i = self.findData(minutes)
        self.setCurrentIndex(i if i >= 0 else self.findData(3))


def plural_shots(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} скрин"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} скрина"
    return f"{n} скринов"


class SessionPage(QWidget):
    ask = Signal(str)
    send_note = Signal()
    stop = Signal()
    copy = Signal()
    new_dialog = Signal()
    history = Signal(int)
    copy_transcript = Signal()
    clear_transcript = Signal()
    clear_answers = Signal()
    export_transcript = Signal()
    snap = Signal()
    clear_shots = Signal()
    export = Signal()
    send_tg = Signal()
    resend_shot = Signal(int)  # index in the full shot list: show this screenshot to the assistant again
    open_shot = Signal(int)  # double click on a thumbnail: open it large

    def __init__(self, minutes: int, parent=None):
        super().__init__(parent)
        self.ai = "Claude"
        self._keys: dict = {}
        self.shot_open = True  # «Открывать скрин двойным кликом»
        self._shots: list[dict] = []

        # transcript card
        self.transcript_card = QFrame()
        self.transcript_card.setObjectName("card")
        tl = QVBoxLayout(self.transcript_card)
        tl.setContentsMargins(4, 8, 4, 4)
        tl.setSpacing(2)
        th = QHBoxLayout()
        th.setContentsMargins(10, 0, 4, 0)
        tt = QLabel("Транскрипт")
        tt.setObjectName("cardTitle")
        self.transcript_info = QLabel()
        self.transcript_info.setObjectName("faint")
        copy_tr = tool_button("copy", "Скопировать весь транскрипт", size=15)
        copy_tr.clicked.connect(self.copy_transcript)
        export_tr = tool_button("export", "Экспорт транскрипта в PDF", size=15)
        export_tr.clicked.connect(self.export_transcript)
        clear_tr = tool_button("trash", "Забыть или очистить транскрипт (и ответы, если нужно)", size=15)
        clear_tr.clicked.connect(self.clear_transcript)
        th.addWidget(tt)
        th.addWidget(self.transcript_info, 1)
        th.addWidget(copy_tr)
        th.addWidget(export_tr)
        th.addWidget(clear_tr)
        self.transcript = TranscriptView()
        tl.addLayout(th)
        tl.addWidget(self.transcript, 1)

        # ask bar
        self.ask_btns = {
            "speech": AskButton("message", "По речи"),
            "screen": AskButton("monitor", "По экрану"),
            "both": AskButton("layers", "Речь + экран"),
        }
        row = QHBoxLayout()
        row.setSpacing(8)
        for mode, b in self.ask_btns.items():
            b.clicked.connect(lambda _=False, m=mode: self.ask.emit(m))
            row.addWidget(b)
        self.snap_btn = AskButton("camera", "Скрин", compact=True)
        self.snap_btn.clicked.connect(self.snap)
        row.addWidget(self.snap_btn)

        # saved context screenshots
        self.shots_strip = QWidget()
        sl = QHBoxLayout(self.shots_strip)
        sl.setContentsMargins(2, 0, 0, 0)
        sl.setSpacing(6)
        cam = QLabel()
        cam.setPixmap(icons.pixmap("camera", theme.MUTED, 15))
        # two lines of a constant width: «5 скринов» over «2 ждут», so the thumbnails never shift when it changes
        self.shots_label = QLabel()
        self.shots_label.setObjectName("faint")
        self.shots_label.setTextFormat(Qt.TextFormat.RichText)
        self.shots_label.setStyleSheet("font-size: 11px;")
        f = self.shots_label.font()
        f.setPixelSize(11)
        from PySide6.QtGui import QFontMetrics
        self.shots_label.setFixedWidth(QFontMetrics(f).horizontalAdvance("12 скринов") + 6)
        self.strip = ThumbStrip()
        self.shots_left = tool_button("left", "Листать скрины назад", size=13)
        self.shots_right = tool_button("right", "Листать скрины вперёд", size=13)
        self.shots_left.clicked.connect(lambda: self.strip.step(-1))
        self.shots_right.clicked.connect(lambda: self.strip.step(1))
        for b in (self.shots_left, self.shots_right):
            b.setFixedSize(20, 28)
            sp = b.sizePolicy()
            sp.setRetainSizeWhenHidden(True)  # the arrows appearing must not shift the thumbnails
            b.setSizePolicy(sp)
            b.hide()
        self.strip.overflow.connect(lambda on: (self.shots_left.setVisible(on), self.shots_right.setVisible(on)))
        self.clear_shots_btn = clear_shots = tool_button("trash", "", size=15)
        clear_shots.clicked.connect(self.clear_shots)
        sl.addWidget(cam)
        sl.addWidget(self.shots_label)
        sl.addWidget(self.shots_left)
        sl.addWidget(self.strip, 1)
        sl.addWidget(self.shots_right)
        sl.addWidget(clear_shots)
        self.shots_strip.hide()
        self.minutes = MinutesBox(minutes)
        self.note = QLineEdit()
        self.note.setObjectName("ask")
        self.note.setPlaceholderText("Свой вопрос или уточнение… (Enter)")
        self.note.setClearButtonEnabled(True)
        self.note.returnPressed.connect(self.send_note)
        send = tool_button("send", "Отправить вопрос вместе с транскриптом", color=theme.ACCENT)
        send.clicked.connect(self.send_note)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(self.minutes)
        row2.addWidget(self.note, 1)
        row2.addWidget(send)

        # answer card
        answer_card = QFrame()
        answer_card.setObjectName("card")
        al = QVBoxLayout(answer_card)
        al.setContentsMargins(4, 6, 4, 4)
        al.setSpacing(0)
        ah = QHBoxLayout()
        ah.setContentsMargins(10, 0, 2, 2)
        ah.setSpacing(2)
        self.state_dot = StatusDot(theme.FAINT)
        self.state = ElidedLabel("Ответ", min_chars=8)  # shrinks with «…»: never runs under the model pill
        self.state.setObjectName("muted")
        self.prev_btn = tool_button("left", "Предыдущий ответ", size=15)
        self.hist_label = QLabel()
        self.hist_label.setObjectName("faint")
        self.next_btn = tool_button("right", "Следующий ответ", size=15)
        self.prev_btn.clicked.connect(lambda: self.history.emit(-1))
        self.next_btn.clicked.connect(lambda: self.history.emit(1))
        self.stop_btn = tool_button("stop", "Остановить ответ", color=theme.ERROR, size=15)
        self.stop_btn.clicked.connect(self.stop)
        copy = tool_button("copy", "Копировать ответ", size=15)
        copy.clicked.connect(self.copy)
        self.export_btn = tool_button("export", "Экспорт в PDF: этот ответ или все ответы сессии, можно вместе с "
                                      "транскриптом", size=15)
        self.export_btn.clicked.connect(self.export)
        self.tg_btn = tool_button("send", "Отправить этот ответ в Telegram", size=15)
        self.tg_btn.clicked.connect(self.send_tg)
        self.tg_btn.hide()  # only while a bot is linked
        forget = tool_button("trash", "Забыть или очистить ответы (и транскрипт, если нужно)", size=15)
        forget.clicked.connect(self.clear_answers)
        # which model answered: a small pill right after the status line
        self.model_tag = QLabel()
        self.model_tag.setStyleSheet(f"color: {theme.MUTED}; border: 1px solid {theme.BORDER_STRONG}; "
                                     "border-radius: 8px; padding: 0px 7px; font-size: 8.5pt;")
        self.model_tag.hide()
        self.model_tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        ah.addWidget(self.state_dot)
        ah.addSpacing(6)
        ah.addWidget(self.state, 1)
        ah.addWidget(self.model_tag)
        ah.addSpacing(4)
        for w in (self.prev_btn, self.hist_label, self.next_btn, self.stop_btn, copy, self.export_btn, self.tg_btn, forget):
            ah.addWidget(w)
        self.answer = AnswerView()
        al.addLayout(ah)
        al.addWidget(self.answer, 1)

        middle = QWidget()
        ml = QVBoxLayout(middle)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(8)
        ml.addLayout(row)
        ml.addLayout(row2)
        ml.addWidget(self.shots_strip)
        ml.addWidget(answer_card, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.transcript_card)
        self.splitter.addWidget(middle)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 6)
        self.splitter.setChildrenCollapsible(False)
        self.transcript_card.setMinimumHeight(90)
        middle.setMinimumHeight(240)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 12)
        lay.addWidget(self.splitter)
        self.set_busy(False)
        self.set_history(0, 0)
        self.set_ai(self.ai)

    def set_shots(self, shots: list[dict]) -> None:
        """shots: [{"thumb": QPixmap, "time": "HH:MM:SS", "state": "pending" | "seen" | "off"}], oldest first."""
        row = self.strip.row
        while row.count() > 1:  # the last item is the stretch
            w = row.takeAt(0).widget()
            if w:
                w.deleteLater()
        grew = len(shots) > len(self._shots)
        self._shots = shots
        for i, s in enumerate(shots):
            t = ShotThumb(self.shot_open)
            t.setCursor(Qt.CursorShape.PointingHandCursor)
            state, ask = s["state"], s.get("ask", "")
            t.setPixmap(_shot_pixmap(s["thumb"], ask, state))
            # only a screenshot that will go with the next question is lit; seen and switched off ones are dim
            lit = shot_color(ask)
            t.setStyleSheet(f"border: 1px {'dashed' if state == 'off' else 'solid'} "
                            f"{lit if state == 'pending' else theme.BORDER}; border-radius: 4px;")
            if state != "pending":
                fx = QGraphicsOpacityEffect(t)
                fx.setOpacity(0.5 if state == "seen" else 0.3)
                t.setGraphicsEffect(fx)
            what = f"Скрин из ответа «{ask}» · {s['time']}" if ask else f"Скрин {s['time']}"
            t.setToolTip(what + " · " + {
                "pending": "уйдёт со следующим вопросом.\nНажмите, чтобы не отправлять его",
                "seen": (f"{self.ai} уже видел его в этом ответе" if ask else f"{self.ai} уже видел") +
                        ".\nНажмите, чтобы он посмотрел на него ещё раз со следующим вопросом",
                "off": "не выбран, не отправится.\nНажмите, чтобы снова выбрать"}[state])
            t.clicked.connect(lambda i=i: self.resend_shot.emit(i))
            t.opened.connect(lambda i=i: self.open_shot.emit(i))
            if self.shot_open:
                t.setToolTip(t.toolTip() + "\nДвойной клик — открыть крупно")
            row.insertWidget(row.count() - 1, t)
        waiting = sum(s["state"] == "pending" for s in shots)
        self.shots_label.setText(f"{plural_shots(len(shots))}<br>" + (
            f"<span style='color:{theme.ACCENT}'>{waiting} ждут</span>" if waiting else "0 ждут"))
        self.shots_label.setToolTip(f"{plural_shots(len(shots))}, со следующим вопросом уйдут: {waiting}")
        self.shots_strip.setVisible(bool(shots))
        if grew:
            self.strip.to_end()

    def set_ai(self, name: str) -> None:
        """Texts that name the assistant (Claude or Gemini)."""
        self.ai = name
        self.snap_btn.setToolTip(f"Скрин в контекст: сохранить экран без ответа.\n{name} учтёт его в следующих ответах")
        self.clear_shots_btn.setToolTip(f"Очистить скрины: {name} перестанет на них опираться")
        self.set_hotkeys(self._keys)
        if self._shots:
            self.set_shots(self._shots)

    def set_hotkeys(self, keys: dict) -> None:
        self._keys = dict(keys)
        self.snap_btn.set_hotkey(keys.get("snap", ""))
        for mode, b in self.ask_btns.items():
            b.set_hotkey(keys.get(mode, ""))
        self.answer.placeholder(self._placeholder_html())

    def _placeholder_html(self) -> str:
        keys = self._keys
        return PLACEHOLDER.format(ai=self.ai, **{m: keys.get(m) or "—" for m in ("speech", "screen", "both", "snap")})

    def clear_answer(self) -> None:
        """An empty answer panel with the «Спросите…» hint (new session, «Начать заново»)."""
        self.answer.placeholder(self._placeholder_html(), force=True)

    def set_busy(self, busy: bool) -> None:
        self.stop_btn.setVisible(busy)

    def set_state(self, text: str, color: str = theme.FAINT) -> None:
        self.state.setText(text)
        self.state.setToolTip(text)
        self.state_dot.set_color(color)

    def set_model(self, text: str, tip: str = "") -> None:
        self.model_tag.setText(text)
        self.model_tag.setToolTip(tip)
        self.model_tag.setVisible(bool(text))

    def set_history(self, index: int, total: int) -> None:
        many = total > 1
        for w in (self.prev_btn, self.next_btn, self.hist_label):
            w.setVisible(many)
        self.hist_label.setText(f"{index + 1}/{total}")
        self.prev_btn.setEnabled(index > 0)
        self.next_btn.setEnabled(index < total - 1)
