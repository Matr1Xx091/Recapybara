import os
import shutil
import threading
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSizePolicy,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from recapybara.core import materials
from recapybara.core.settings import MAX_RECENT_FOLDERS
from recapybara.ui import icons, theme
from recapybara.ui.controls import tool_button
from recapybara.ui.lectures_panel import LecturesPanel

ROLE_REL = Qt.ItemDataRole.UserRole


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


class DropHint(QLabel):
    """Empty-folder hint in a dashed rounded frame. Painted by hand: a stylesheet dashed border with a radius
    comes out ragged at fractional display scaling (125 %, 150 %)."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setObjectName("muted")
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(90)
        self.setContentsMargins(14, 10, 14, 10)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.BORDER_STRONG), 1.2)
        pen.setDashPattern([4, 3])
        pen.setCosmetic(True)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        p.end()
        super().paintEvent(e)


class MaterialsPanel(QWidget):
    """Files from the materials folder with checkboxes. Selected files are studied by Claude at session start."""

    changed = Signal()
    _info = Signal(int, list)

    def __init__(self, folder: str, selected: list[str], recent: list[str] | None = None,
                 lectures_dir: str = "", lectures: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.folder = Path(folder)
        self._recent = [str(self.folder)] + [p for p in (recent or []) if Path(p) != self.folder]
        self._selected = set(selected)
        self._gen = 0
        self._infos: dict[str, materials.Material] = {}
        self.setAcceptDrops(True)

        self.folder_combo = QComboBox()
        self.folder_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.folder_combo.setMinimumContentsLength(8)
        self.folder_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folder_combo.setToolTip("Папка, из которой берутся материалы. Недавние папки — в списке")
        self.folder_combo.activated.connect(lambda i: self.set_folder(self.folder_combo.itemData(i)))
        choose = QPushButton(" Папка…")
        choose.setToolTip("Выбрать другую папку с материалами")
        choose.setIcon(icons.icon("folder", theme.ACCENT, 16))
        choose.clicked.connect(self.change_folder)
        add = tool_button("plus", "Добавить файлы в эту папку", size=16)
        open_ = tool_button("external", "Открыть папку в проводнике", size=16)
        refresh = tool_button("refresh", "Обновить список файлов", size=16)
        add.clicked.connect(self.add_files)
        open_.clicked.connect(self.open_folder)
        refresh.clicked.connect(self.refresh)
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addWidget(self.folder_combo, 1)
        top.addWidget(choose)
        for b in (add, open_, refresh):
            top.addWidget(b)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(16, 16))
        self.tree.setMinimumHeight(150)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemChanged.connect(self._on_item_changed)

        self.empty = DropHint("Папка пуста. Перетащите сюда PDF, Word, PowerPoint, текст или картинки "
                              "или нажмите «+».")

        self.lectures = LecturesPanel(lectures_dir, lectures or [])
        self.lectures.changed.connect(self._on_lectures)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {theme.BORDER}; border: none;")

        self.summary = QLabel()
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addLayout(top)
        lay.addWidget(self.tree)
        lay.addWidget(self.empty)
        lay.addSpacing(4)
        lay.addWidget(sep)
        lay.addSpacing(4)
        lay.addWidget(self.lectures)
        lay.addWidget(self.summary)

        self.watcher = QFileSystemWatcher(self)
        self._debounce = QTimer(self, singleShot=True, interval=600)
        self._debounce.timeout.connect(self.refresh)
        self.watcher.directoryChanged.connect(lambda _p: self._debounce.start())
        self._info.connect(self._on_info)
        self.refresh()

    # ---------- data ----------
    def selected(self) -> list[str]:
        return [r for r in materials.scan(self.folder) if r in self._selected]

    def recent(self) -> list[str]:
        return self._recent[:MAX_RECENT_FOLDERS]

    def _fill_folders(self) -> None:
        c = self.folder_combo
        c.blockSignals(True)
        c.clear()
        for p in self.recent():
            path = Path(p)
            c.addItem(icons.icon("folder", theme.MUTED, 16), f"{path.name or p}   ·   {path.parent}", p)
            c.setItemData(c.count() - 1, p, Qt.ItemDataRole.ToolTipRole)
        c.setCurrentIndex(0)
        c.blockSignals(False)

    def set_folder(self, path: str) -> None:
        if not path or Path(path) == self.folder:
            return
        self.folder = Path(path)
        self._recent = [str(self.folder)] + [p for p in self._recent if Path(p) != self.folder]
        self._selected = set()
        self._infos.clear()
        self.refresh()
        self.changed.emit()

    def refresh(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self._fill_folders()
        files = materials.scan(self.folder)
        self.tree.blockSignals(True)
        self.tree.clear()
        folders: dict[str, QTreeWidgetItem] = {}
        for rel in files:
            parts = rel.split("/")
            parent = self.tree.invisibleRootItem()
            for i, name in enumerate(parts[:-1]):
                key = "/".join(parts[:i + 1])
                if key not in folders:
                    it = QTreeWidgetItem(parent, [name, ""])
                    it.setIcon(0, icons.icon("folder", theme.ACCENT, 16))
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
                    it.setExpanded(True)
                    folders[key] = it
                parent = folders[key]
            item = QTreeWidgetItem(parent, [parts[-1], self._info_text(rel)])
            item.setIcon(0, icons.icon("file", theme.MUTED, 16))
            item.setData(0, ROLE_REL, rel)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if rel in self._selected else Qt.CheckState.Unchecked)
            item.setForeground(1, self.palette().placeholderText())
            item.setToolTip(0, rel)
        self.tree.blockSignals(False)
        self.tree.setVisible(bool(files))
        self.empty.setVisible(not files)
        dirs = [str(self.folder)] + [str(self.folder / k) for k in folders]
        old = self.watcher.directories()
        if old:
            self.watcher.removePaths(old)
        self.watcher.addPaths([d for d in dirs if os.path.isdir(d)])
        self._recompute()

    def _info_text(self, rel: str) -> str:
        m = self._infos.get(rel)
        if not m:
            return ""
        if m.kind == "error":
            return f"⚠ {m.note}"
        return f"{m.note} · {materials.format_tokens(m.tokens)}"

    def _on_item_changed(self, item: QTreeWidgetItem, col: int) -> None:
        if col != 0:
            return
        self._collect_selection()
        self._recompute()
        self.changed.emit()

    def _collect_selection(self) -> None:
        sel = set()

        def walk(it: QTreeWidgetItem):
            for i in range(it.childCount()):
                c = it.child(i)
                rel = c.data(0, ROLE_REL)
                if rel and c.checkState(0) == Qt.CheckState.Checked:
                    sel.add(rel)
                walk(c)
        walk(self.tree.invisibleRootItem())
        self._selected = sel

    def _recompute(self) -> None:
        rels = self.selected()
        self._gen += 1
        gen = self._gen
        self._update_summary()
        if rels:
            folder = self.folder
            threading.Thread(target=lambda: self._info.emit(gen, materials.load_many(folder, rels)),
                             daemon=True).start()

    def _on_info(self, gen: int, items: list) -> None:
        for m in items:
            self._infos[m.rel] = m
        self.tree.blockSignals(True)

        def walk(it: QTreeWidgetItem):
            for i in range(it.childCount()):
                c = it.child(i)
                rel = c.data(0, ROLE_REL)
                if rel:
                    c.setText(1, self._info_text(rel))
                walk(c)
        walk(self.tree.invisibleRootItem())
        self.tree.blockSignals(False)
        if gen == self._gen:
            self._update_summary()

    def _on_lectures(self) -> None:
        self._update_summary()
        self.changed.emit()

    def _update_summary(self) -> None:
        rels = self.selected()
        lecs = self.lectures.selected_lectures()
        total_files = len(materials.scan(self.folder))
        if not rels and not lecs:
            self.summary.setText(f"Ничего не выбрано · файлов в папке: {total_files}. "
                                 "Отметьте файлы или прошлые лекции, и ассистент изучит их в начале сессии.")
            self.summary.setObjectName("muted")
        else:
            known = [self._infos[r] for r in rels if r in self._infos]
            tokens = materials.total_tokens(known) + sum(l.tokens for l in lecs)
            pending = len(rels) - len(known)
            parts = []
            if rels:
                parts.append(f"{len(rels)} из {total_files} " + _plural(total_files, "файла", "файлов", "файлов"))
            if lecs:
                parts.append(f"{len(lecs)} " + _plural(len(lecs), "лекция", "лекции", "лекций"))
            text = f"Выбрано {' и '.join(parts)} · {materials.format_tokens(tokens)}"
            if pending:
                text += " · считаю…"
            errors = [m.rel for m in known if m.kind == "error"]
            if errors:
                text += f"\nНе удалось прочитать: {', '.join(errors)}"
            if tokens > materials.WARN_TOKENS:
                text += "\nМного материалов: ответы будут медленнее и сильнее расходуют лимит подписки."
                self.summary.setObjectName("warn")
            else:
                self.summary.setObjectName("muted")
            self.summary.setText(text)
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)

    # ---------- files ----------
    def _copy_in(self, paths: list[str]) -> None:
        added = []
        for p in paths:
            src = Path(p)
            if src.is_dir():
                for f in src.rglob("*"):
                    if f.is_file() and f.suffix.lower() in materials.SUPPORTED:
                        dest = self.folder / src.name / f.relative_to(src)
                        added.append(self._copy(f, dest))
            elif src.suffix.lower() in materials.SUPPORTED:
                added.append(self._copy(src, self.folder / src.name))
        for rel in filter(None, added):
            self._selected.add(rel)
        self.refresh()
        self.changed.emit()

    def _copy(self, src: Path, dest: Path) -> str | None:
        try:
            if src.resolve() == dest.resolve():
                return dest.relative_to(self.folder).as_posix()
            dest.parent.mkdir(parents=True, exist_ok=True)
            n = 2
            stem, suffix = dest.stem, dest.suffix
            while dest.exists():
                dest = dest.with_name(f"{stem} ({n}){suffix}")
                n += 1
            shutil.copy2(src, dest)
            return dest.relative_to(self.folder).as_posix()
        except OSError:
            return None

    def add_files(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(materials.SUPPORTED))
        files, _ = QFileDialog.getOpenFileNames(self, "Добавить материалы", str(Path.home()),
                                                f"Материалы ({exts});;Все файлы (*)")
        if files:
            self._copy_in(files)

    def open_folder(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    def change_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Папка с материалами", str(self.folder))
        if d:
            self.set_folder(str(Path(d)))

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._copy_in(paths)
            e.acceptProposedAction()
