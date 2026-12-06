"""«Экспорт в PDF» dialog: this answer or all answers of the session, one PDF or one per answer."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal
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


class ExportDialog(QWidget):
    """Shown inside the main window (overlay card), not as a separate window."""

    accepted = Signal()
    rejected = Signal()

    def __init__(self, total: int, current: int, folder: Path, open_after: bool, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.total = total

        title = QLabel("Экспорт ответов в PDF")
        title.setObjectName("h1")
        sub = QLabel("Формулы, таблицы и списки сохранятся так же, как в окне ответа. "
                     "Для каждой сессии создаётся своя папка.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)

        self.what = Segmented({"one": f"Этот ответ ({current + 1}-й)",
                               "all": f"Все ответы ({total})"})
        self.what.set_value("all" if total > 1 and current < 0 else "one")
        self.what.setEnabled(total > 1)
        self.how = Segmented({"single": "Одним PDF", "many": "Каждый отдельным PDF"})
        self.how.set_value("single")
        self.page_breaks = QCheckBox("Каждый ответ с новой страницы")
        self.how_box = QWidget()
        hb = QVBoxLayout(self.how_box)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(8)
        hb.addWidget(self._caption("Как сохранить"))
        hb.addWidget(self.how)
        hb.addWidget(self.page_breaks)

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
        self.open_after = QCheckBox("Открыть папку после экспорта")
        self.open_after.setChecked(open_after)

        self.summary = QLabel()
        self.summary.setObjectName("muted")
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.rejected)
        self.ok = QPushButton(" Экспортировать")
        self.ok.setObjectName("primary")
        self.ok.setIcon(icons.icon("export", "#0c0f22", 16))
        self.ok.clicked.connect(self.accepted)
        buttons = QHBoxLayout()
        buttons.addWidget(self.summary, 1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(4)
        lay.addWidget(self._caption("Что экспортировать"))
        lay.addWidget(self.what)
        lay.addWidget(self.how_box)
        lay.addSpacing(2)
        lay.addWidget(self._caption("Куда"))
        lay.addLayout(prow)
        lay.addWidget(self.open_after)
        lay.addSpacing(6)
        lay.addLayout(buttons)

        self.what.changed.connect(self._update)
        self.how.changed.connect(self._update)
        self._update()

    @staticmethod
    def _caption(text: str) -> QLabel:
        l = QLabel(text)
        l.setObjectName("cardTitle")
        return l

    def _choose(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Куда сохранять PDF", str(self.folder.parent))
        if d:
            self.folder = Path(d) / self.folder.name
            self._update()

    def _update(self) -> None:
        all_ = self.what.value() == "all"
        many = self.how.value() == "many"
        self.how_box.setVisible(all_)
        self.page_breaks.setVisible(all_ and not many)
        self.path_label.setText(str(self.folder))
        if not all_:
            self.summary.setText("1 файл")
        elif many:
            self.summary.setText(_plural(self.total, "файл", "файла", "файлов"))
        else:
            self.summary.setText("1 файл · " + _plural(self.total, "ответ", "ответа", "ответов"))
        self.updateGeometry()
        if self.parent() is not None and hasattr(self.window(), "overlay"):
            self.window().overlay._fit()

    def choice(self) -> dict:
        all_ = self.what.value() == "all"
        return {"all": all_, "many": all_ and self.how.value() == "many",
                "page_breaks": self.page_breaks.isChecked(), "folder": self.folder,
                "open_after": self.open_after.isChecked()}
