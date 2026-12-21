"""Past lectures in the materials card: saved transcripts as date cards that can be ticked like files.

The assistant then studies the ticked transcripts at session start together with the files."""
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)

from recapybara.core import materials
from recapybara.core.materials import Lecture
from recapybara.ui import icons, theme
from recapybara.ui.controls import ElidedLabel, tool_button

CARD_H = 64
GAP = 6
VISIBLE = 3.5          # cards visible without scrolling: the list keeps one height, it does not jump
SEARCH_FROM = 5        # the search field appears when there are this many lectures


class _Check(QWidget):
    """Round tick on the right of a card."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(22, 22)
        self.on = False
        self.hover = False

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(r)
            p.drawPixmap(4, 4, icons.pixmap("check", "#ffffff", 14, stroke=2.6))
        else:
            pen = QPen(QColor(theme.MUTED if self.hover else theme.BORDER_STRONG), 1.5)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r)
        p.end()


class LectureCard(QFrame):
    toggled = Signal(str, bool)

    def __init__(self, lec: Lecture, recording: bool = False, parent=None):
        super().__init__(parent)
        self.lec = lec
        self.on = False
        self._hover = False
        self.setObjectName("lecCard")
        self.setFixedHeight(CARD_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

        self.badge = QLabel()
        self.badge.setFixedSize(44, 44)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        d = lec.started
        end = d + timedelta(seconds=lec.seconds)
        span = f"{d:%H:%M}–{end:%H:%M}" if lec.seconds >= 60 else f"{d:%H:%M}"
        self.title = ElidedLabel(f"{materials.lecture_day(d)} · {span}", min_chars=10)
        meta = [materials.format_duration(lec.seconds) if lec.seconds >= 60 else "меньше минуты",
                f"{lec.words} слов", materials.format_tokens(lec.tokens)]
        if recording:
            meta.insert(0, "● идёт запись")
        self.meta = ElidedLabel(" · ".join(meta), min_chars=10)
        self.preview = ElidedLabel(f"«{lec.preview}»" if lec.preview else "", min_chars=10)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.setContentsMargins(0, 0, 0, 0)
        text.addWidget(self.title)
        text.addWidget(self.meta)
        text.addWidget(self.preview)

        self.open = tool_button("external", "Открыть транскрипт", size=15, color=theme.MUTED)
        self.open.clicked.connect(self._open_file)
        self.open.setVisible(False)
        self.check = _Check()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 12, 8)
        lay.setSpacing(12)
        lay.addWidget(self.badge)
        lay.addLayout(text, 1)
        lay.addWidget(self.open)
        lay.addWidget(self.check)
        self.setToolTip(f"{lec.title}\n{lec.phrases} фраз · {lec.words} слов\n"
                        "Нажмите, чтобы ассистент изучил эту лекцию в начале сессии")
        self._style()

    def set_on(self, on: bool) -> None:
        if on != self.on:
            self.on = on
            self._style()

    def _style(self) -> None:
        on, hover = self.on, self._hover
        bg = theme.ACCENT_SOFT if on else (theme.SURFACE_3 if hover else theme.SURFACE_2)
        border = theme.ACCENT if on else (theme.BORDER_STRONG if hover else theme.BORDER)
        self.setStyleSheet(f"QFrame#lecCard {{ background: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
                           " QLabel { background: transparent; }")
        d = self.lec.started
        day_color, month_color = ("#ffffff", "#dfe3ff") if on else (theme.ACCENT_HOVER, theme.MUTED)
        self.badge.setText(f"<div style='line-height:95%'><span style='font-size:14pt; font-weight:700; "
                           f"color:{day_color}'>{d.day}</span><br><span style='font-size:7.5pt; "
                           f"color:{month_color}'>{materials.MONTHS_SHORT[d.month - 1]}</span></div>")
        self.badge.setStyleSheet(f"background: {theme.ACCENT if on else theme.ACCENT_SOFT}; border-radius: 10px;")
        self.title.setStyleSheet(f"font-weight: 600; color: {theme.TEXT};")
        rec = self.meta.text().startswith("●")
        self.meta.setStyleSheet(f"color: {theme.ERROR if rec else theme.MUTED}; font-size: 8.5pt;")
        self.preview.setStyleSheet(f"color: {theme.FAINT}; font-size: 8.5pt; font-style: italic;")
        self.check.on, self.check.hover = on, hover
        self.check.update()

    def enterEvent(self, e) -> None:
        self._hover = True
        self.open.setVisible(True)
        self._style()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover = False
        self.open.setVisible(False)
        self._style()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.set_on(not self.on)
            self.toggled.emit(self.lec.name, self.on)

    def _open_file(self) -> None:
        folder = self.property("folder")
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(folder) / self.lec.name)))


class LecturesPanel(QWidget):
    """«Прошлые лекции»: a header with a counter and a search, then the lecture cards."""

    changed = Signal()

    def __init__(self, folder: str, selected: list[str], parent=None):
        super().__init__(parent)
        self.folder = Path(folder)
        self._selected = set(selected)
        self._lectures: list[Lecture] = []
        self._cards: dict[str, LectureCard] = {}
        self._recording = ""  # file of the session that is being recorded now

        icon = QLabel()
        icon.setPixmap(icons.pixmap("mic", theme.ACCENT, 16))
        title = QLabel("Прошлые лекции")
        title.setStyleSheet("font-weight: 600;")
        self.count = QLabel()
        self.count.setStyleSheet(f"background: {theme.SURFACE_3}; color: {theme.MUTED}; border-radius: 8px;"
                                 " padding: 1px 7px; font-size: 8.5pt;")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по дате или словам…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(190)
        self.search.textChanged.connect(self._filter)
        self.clear_btn = QLabel("<a href='#' style='color:%s; text-decoration:none'>Снять все</a>" % theme.ACCENT_HOVER)
        self.clear_btn.setToolTip("Снять отметки со всех лекций")
        self.clear_btn.linkActivated.connect(lambda _l: self.set_selected([]) or self.changed.emit())
        open_ = tool_button("external", "Открыть папку с транскриптами", size=16)
        open_.clicked.connect(self._open_folder)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(icon)
        head.addWidget(title)
        head.addWidget(self.count)
        head.addStretch(1)
        head.addWidget(self.clear_btn)
        head.addWidget(self.search)
        head.addWidget(open_)

        self.list = QWidget()
        self.list_lay = QVBoxLayout(self.list)
        self.list_lay.setContentsMargins(0, 0, 4, 0)
        self.list_lay.setSpacing(GAP)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.list)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.empty = QLabel("Здесь появятся транскрипты прошлых лекций: включите «Сохранять транскрипт в файл» "
                            "в разделе «Приватность и работа в фоне», и после записи лекция окажется в этом списке.")
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self.nothing = QLabel("Ничего не нашлось")
        self.nothing.setObjectName("muted")
        self.nothing.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addLayout(head)
        lay.addWidget(self.scroll)
        lay.addWidget(self.nothing)
        lay.addWidget(self.empty)

        self.watcher = QFileSystemWatcher(self)
        self._debounce = QTimer(self, singleShot=True, interval=800)
        self._debounce.timeout.connect(self.refresh)
        self.watcher.directoryChanged.connect(lambda _p: self._debounce.start())
        self.refresh()

    # ---------- data ----------
    def selected(self) -> list[str]:
        names = {lec.name for lec in self._lectures}
        return [n for n in self._selected if n in names]

    def selected_lectures(self) -> list[Lecture]:
        return [lec for lec in self._lectures if lec.name in self._selected]

    def total(self) -> int:
        return len(self._lectures)

    def set_selected(self, names: list[str]) -> None:
        self._selected = set(names)
        for name, card in self._cards.items():
            card.set_on(name in self._selected)
        self._update_head()

    def set_recording(self, name: str) -> None:
        """Marks the transcript of the running session («● идёт запись»); "" when the session is over."""
        if name != self._recording:
            self._recording = name
            self.refresh()

    def set_folder(self, folder: str) -> None:
        if Path(folder) != self.folder:
            self.folder = Path(folder)
            self.refresh()

    def refresh(self) -> None:
        self._lectures = materials.scan_lectures(self.folder)
        while self.list_lay.count():
            it = self.list_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._cards.clear()
        for lec in self._lectures:
            card = LectureCard(lec, lec.name == self._recording)
            card.setProperty("folder", str(self.folder))
            card.set_on(lec.name in self._selected)
            card.toggled.connect(self._on_toggled)
            self.list_lay.addWidget(card)
            self._cards[lec.name] = card
        self.list_lay.addStretch(1)
        n = len(self._lectures)
        self.scroll.setFixedHeight(int(min(n, VISIBLE) * (CARD_H + GAP)))
        self.scroll.setVisible(bool(n))
        self.empty.setVisible(not n)
        self.search.setVisible(n >= SEARCH_FROM)
        self._filter(self.search.text())
        old = self.watcher.directories()
        if old:
            self.watcher.removePaths(old)
        if self.folder.is_dir():
            self.watcher.addPath(str(self.folder))

    def _on_toggled(self, name: str, on: bool) -> None:
        (self._selected.add if on else self._selected.discard)(name)
        self._update_head()
        self.changed.emit()

    def _update_head(self) -> None:
        n, k = len(self._lectures), len(self.selected())
        self.count.setText(f"{k} из {n}" if k else str(n))
        self.count.setVisible(bool(n))
        self.clear_btn.setVisible(bool(k))

    def _filter(self, query: str) -> None:
        q = query.strip().lower()
        shown = 0
        for lec in self._lectures:
            card = self._cards[lec.name]
            hit = not q or q in card.title.text().lower() or q in f"{lec.started:%d.%m.%Y}" \
                or q in lec.text.lower()
            card.setVisible(hit)
            shown += hit
        self.nothing.setVisible(bool(self._lectures) and not shown)
        self._update_head()

    def _open_folder(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))
