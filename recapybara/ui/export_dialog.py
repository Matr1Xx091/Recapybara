"""«Экспорт в PDF» dialog (answers, optionally with the transcript, or the transcript alone) and the «Забыть» card.

Both cards keep one size whatever is chosen in them (nothing appears or disappears, unavailable options go grey,
hints get the height of their longest variant), and both start with the choices made the last time."""
from pathlib import Path

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)

from recapybara.ui import icons, theme
from recapybara.ui.controls import Segmented


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


def _caption(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("cardTitle")
    return l


class StableHint(QLabel):
    """A wrapped hint whose height is that of its longest variant: switching options never resizes the card."""

    def __init__(self, variants: list[str], parent=None):
        super().__init__(parent)
        self.variants = variants
        self.setObjectName("faint")
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        fm = self.fontMetrics()
        flags = int(Qt.TextFlag.TextWordWrap)
        return max(fm.boundingRect(QRect(0, 0, max(50, w), 10000), flags, t).height() for t in self.variants) + 2


def _refit(w: QWidget) -> None:
    w.updateGeometry()
    if w.parent() is not None and hasattr(w.window(), "overlay"):
        w.window().overlay._fit()


class ExportDialog(QWidget):
    """Shown inside the main window (overlay card), not as a separate window.

    answers: (fresh, with forgotten) numbers of answers; lines: the same for transcript phrases. «Забытое» is what
    the assistant was told to forget or what was cleared from the screen: in the PDF it is marked."""

    accepted = Signal()
    rejected = Signal()

    def __init__(self, folder: Path, open_after: bool, last: dict, answers=(0, 0), current: int = 0,
                 lines=(0, 0), transcript_only: bool = False, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.answers, self.lines, self.only = answers, lines, transcript_only
        old_ans, old_lines = answers[1] - answers[0], lines[1] - lines[0]

        title = QLabel("Экспорт транскрипта в PDF" if transcript_only else "Экспорт ответов в PDF")
        title.setObjectName("h1")
        sub = QLabel(("Фразы с метками времени и того, кто говорит; формулы сохранятся как в окне. "
                      if transcript_only else "Формулы, таблицы и списки сохранятся так же, как в окне ответа. ")
                     + "Для каждой сессии создаётся своя папка.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(4)

        self.what = Segmented({"one": f"Этот ответ ({current}-й)", "all": "Все ответы"})
        self.how = Segmented({"single": "Одним PDF", "many": "Каждый отдельным PDF"})
        self.page_breaks = QCheckBox("Каждый ответ с новой страницы")
        self.with_tr = QCheckBox("Добавить транскрипт сессии")
        self.with_tr.setToolTip("Транскрипт пойдёт в конец PDF с новой страницы "
                                "(при «Каждый отдельным PDF» — отдельным файлом)")
        if not transcript_only:
            lay.addWidget(_caption("Что экспортировать"))
            lay.addWidget(self.what)
            self.how_caption = _caption("Как сохранить")
            lay.addWidget(self.how_caption)
            lay.addWidget(self.how)
            lay.addWidget(self.page_breaks)
            if lines[1]:
                lay.addWidget(self.with_tr)
        # what the assistant forgot / what was cleared: in or out, marked in the PDF
        parts = []
        if old_ans and not transcript_only:
            parts.append(_plural(old_ans, "ответ", "ответа", "ответов"))
        if old_lines:
            parts.append(_plural(old_lines, "фраза", "фразы", "фраз"))
        self.forgotten = QCheckBox(f"Включить забытое и очищенное ({', '.join(parts)})")
        self.forgotten.setToolTip("То, что ассистент забыл или что убрано с экрана. В PDF оно помечено "
                                  "и выглядит бледнее")
        self.has_old = bool(parts)
        if parts:
            lay.addWidget(self.forgotten)

        lay.addSpacing(2)
        lay.addWidget(_caption("Куда"))
        self.path_label = QLabel()
        self.path_label.setObjectName("faint")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        change = QPushButton(" Изменить…")
        change.setIcon(icons.icon("folder", theme.ACCENT, 16))
        change.clicked.connect(self._choose)
        prow = QHBoxLayout()
        prow.addWidget(self.path_label, 1)
        prow.addWidget(change, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(prow)
        self.open_after = QCheckBox("Открыть папку после экспорта")
        self.open_after.setChecked(open_after)
        lay.addWidget(self.open_after)
        lay.addSpacing(4)

        self.summary = QLabel()  # its own line: the buttons never squeeze it
        self.summary.setObjectName("muted")
        lay.addWidget(self.summary)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.rejected)
        self.ok = QPushButton(" Экспортировать")
        self.ok.setObjectName("primary")
        self.ok.setIcon(icons.icon("export", "#0c0f22", 16))
        self.ok.clicked.connect(self.accepted)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        lay.addLayout(buttons)

        # the last choices
        self.what.set_value(last.get("what", "one") if answers[1] > 1 else "one")
        self.what.setEnabled(answers[1] > 1)
        self.how.set_value(last.get("how", "single"))
        self.page_breaks.setChecked(bool(last.get("page_breaks", False)))
        self.with_tr.setChecked(bool(last.get("transcript", False)))
        self.forgotten.setChecked(bool(last.get("forgotten", False)))

        for sig in (self.what.changed, self.how.changed):
            sig.connect(self._update)
        for box in (self.with_tr, self.forgotten, self.page_breaks):
            box.toggled.connect(self._update)
        self._update()

    def _choose(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Куда сохранять PDF", str(self.folder.parent))
        if d:
            self.folder = Path(d) / self.folder.name
            self._update()

    def _update(self) -> None:
        old = self.forgotten.isChecked() and self.has_old
        n_ans = self.answers[1] if old else self.answers[0]
        n_lines = self.lines[1] if old else self.lines[0]
        self.what.buttons["all"].setText(f"Все ответы ({n_ans})")
        all_ = self.what.value() == "all" and not self.only
        many = self.how.value() == "many"
        # nothing hides: what does not apply right now just goes grey, so the card keeps its size
        self.how.setEnabled(all_)
        if hasattr(self, "how_caption"):
            self.how_caption.setEnabled(all_)
        self.page_breaks.setEnabled(all_ and not many)
        self.path_label.setText(str(self.folder))
        tr = self.with_tr.isChecked() and self.lines[1] > 0
        if self.only:
            text = "1 файл · " + _plural(n_lines, "фраза", "фразы", "фраз")
        elif not all_:
            text = "1 файл" + (" · ответ и транскрипт" if tr else "")
        elif many:
            text = _plural(n_ans + (1 if tr else 0), "файл", "файла", "файлов") + (" · транскрипт отдельным" if tr else "")
        else:
            text = "1 файл · " + _plural(n_ans, "ответ", "ответа", "ответов") + (" и транскрипт" if tr else "")
        if old:
            text += " · с забытым"
        self.summary.setText(text)
        self.ok.setEnabled(n_lines > 0 if self.only else True)
        _refit(self)

    def choice(self) -> dict:
        all_ = self.what.value() == "all" and not self.only
        return {"all": all_, "many": all_ and self.how.value() == "many",
                "page_breaks": self.page_breaks.isChecked(), "folder": self.folder,
                "open_after": self.open_after.isChecked(),
                "transcript": self.with_tr.isChecked() and self.lines[1] > 0,
                "forgotten": self.forgotten.isChecked() and self.has_old,
                # remembered for the next time (also the boxes that do not apply right now)
                "last": {"what": self.what.value() or "one", "how": self.how.value() or "single",
                         "page_breaks": self.page_breaks.isChecked(), "transcript": self.with_tr.isChecked(),
                         "forgotten": self.forgotten.isChecked()}}


FORGET_HINTS = {
    "keep": "{what} {stay} в окне ({dim}), {it} можно читать, копировать и экспортировать. Но {ai} {it} "
            "больше не видит: новые вопросы — с чистого листа.",
    "hide": "{what} {go} из окна и из памяти {ai}. В экспорт PDF {it} всё ещё можно включить "
            "(«Включить забытое и очищенное»).",
}


class ForgetDialog(QWidget):
    """«Забыть» / «Очистить»: what the assistant forgets (the transcript, the answers or both) and whether it stays
    on screen dimmed or disappears from it. Materials and screenshots are never touched."""

    accepted = Signal()
    rejected = Signal()

    def __init__(self, ai: str, last: dict, has_transcript: bool, has_answers: bool, parent=None):
        super().__init__(parent)
        self.ai = ai
        title = QLabel("Забыть или очистить")
        title.setObjectName("h1")
        sub = QLabel(f"{ai} перестанет опираться на то, что вы отметите. Материалы и скрины останутся.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        self.tr = QCheckBox("Транскрипт" + ("" if has_transcript else " (пока пуст)"))
        self.ans = QCheckBox("Ответы" + ("" if has_answers else " (пока нет)"))
        self.tr.setChecked(bool(last.get("transcript", True)))
        self.ans.setChecked(bool(last.get("answers", False)))
        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(self.tr)
        row.addWidget(self.ans)
        row.addStretch(1)
        self.how = Segmented({"keep": "Забыть", "hide": "Очистить"})
        self.how.set_value(last.get("how", "keep") if last.get("how") in ("keep", "hide") else "keep")
        variants = [self._hint(t, a, h) for t, a in ((True, False), (False, True), (True, True))
                    for h in ("keep", "hide")] + ["Отметьте, что забыть."]
        self.hint = StableHint(variants)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.rejected)
        self.ok = QPushButton()
        self.ok.setObjectName("primary")
        self.ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ok.setMinimumWidth(130)  # «Забыть» and «Очистить»: the same button width
        self.ok.clicked.connect(self.accepted)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(2)
        lay.addWidget(_caption("Что"))
        lay.addLayout(row)
        lay.addWidget(_caption("Как"))
        lay.addWidget(self.how)
        lay.addWidget(self.hint)
        lay.addSpacing(4)
        lay.addLayout(buttons)
        for w in (self.tr, self.ans):
            w.toggled.connect(self._update)
        self.how.changed.connect(self._update)
        self._update()

    def _hint(self, tr: bool, ans: bool, how: str) -> str:
        what = " и ".join(w for w, on in (("транскрипт", tr), ("ответы", ans)) if on)
        one = tr and not ans  # «транскрипт» is singular, «ответы» plural
        return FORGET_HINTS[how].format(what=what.capitalize(), ai=self.ai, it="его" if one else "их",
                                        stay="останется" if one else "останутся",
                                        dim="потускнеет" if one else "потускнеют",
                                        go="исчезнет" if one else "исчезнут")

    def _update(self) -> None:
        tr, ans, how = self.tr.isChecked(), self.ans.isChecked(), self.how.value() or "keep"
        self.hint.setText(self._hint(tr, ans, how) if tr or ans else "Отметьте, что забыть.")
        hide = how == "hide"
        self.ok.setText("Очистить" if hide else "Забыть")
        self.ok.setEnabled(tr or ans)
        self.ok.setStyleSheet(f"QPushButton {{ background: {theme.ERROR}; color: #1a0b0b; border: none; }}"
                              if hide and (tr or ans) else "")
        _refit(self)

    def choice(self) -> dict:
        return {"transcript": self.tr.isChecked(), "answers": self.ans.isChecked(),
                "hide": self.how.value() == "hide", "how": self.how.value() or "keep"}
