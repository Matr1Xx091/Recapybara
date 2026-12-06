"""Several API keys of one service in the settings: pick one, give it a name, add or remove, auto switching."""
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit

from recapybara.core.keys import key_title
from recapybara.ui.controls import SwitchRow, tool_button


class KeyRing(QObject):
    """Drives an existing key QLineEdit: it always shows the chosen key. Widgets: pick_row (list + «+» + trash),
    name (QLineEdit), auto (SwitchRow, visible with two keys or more)."""

    picked = Signal()  # another key is shown now (the status dot of the check is stale)

    def __init__(self, key_edit: QLineEdit, service: str, auto_text: str, parent=None):
        super().__init__(parent)
        self.key_edit = key_edit
        self.keys: list[list[str]] = [["Основной", ""]]
        self.index = 0
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(10)
        self.combo.setToolTip(f"Какой ключ {service} сейчас работает. У каждого ключа свои лимиты")
        self.add_btn = tool_button("plus", f"Добавить ещё один ключ {service}", size=15)
        self.del_btn = tool_button("trash", "Удалить этот ключ", size=15)
        self.pick_row = QHBoxLayout()
        self.pick_row.setSpacing(6)
        self.pick_row.addWidget(self.combo, 1)
        self.pick_row.addWidget(self.add_btn)
        self.pick_row.addWidget(self.del_btn)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Например: Учёба, Запасной…")
        self.name.setMaxLength(30)
        self.auto = SwitchRow("Переключать ключи автоматически", True, auto_text)
        self.combo.currentIndexChanged.connect(self._on_pick)
        self.name.textEdited.connect(self._on_name)
        self.key_edit.textEdited.connect(self._on_key)
        self.add_btn.clicked.connect(self.add)
        self.del_btn.clicked.connect(self.remove)

    def load(self, keys: list, active: int, auto: bool, single: str = "") -> None:
        self.keys = [list(k) for k in keys] or [["Основной", single]]
        self.index = min(max(0, active), len(self.keys) - 1)
        self.auto.setChecked(auto)
        self._fill()

    def _fill(self) -> None:
        self.combo.blockSignals(True)
        self.combo.clear()
        for i, (name, key) in enumerate(self.keys):
            self.combo.addItem(key_title(name, key, i))
        self.combo.setCurrentIndex(self.index)
        self.combo.blockSignals(False)
        fm = self.combo.fontMetrics()
        self.combo.view().setMinimumWidth(min(420, max((fm.horizontalAdvance(self.combo.itemText(i))
                                                        for i in range(self.combo.count())), default=0) + 40))
        name, key = self.keys[self.index]
        self.name.setText(name)
        if self.key_edit.text() != key:
            self.key_edit.setText(key)
        self.del_btn.setEnabled(len(self.keys) > 1 or bool(key))
        self.auto.setVisible(len(self.keys) > 1)

    def _on_pick(self, i: int) -> None:
        if 0 <= i < len(self.keys) and i != self.index:
            self.index = i
            self._fill()
            self.picked.emit()

    def _on_name(self, text: str) -> None:
        self.keys[self.index][0] = text.strip()
        self._fill()

    def _on_key(self, text: str) -> None:
        self.keys[self.index][1] = text.strip()
        self._fill()

    def add(self) -> None:
        names = {n for n, _ in self.keys}
        n = len(self.keys) + 1
        while f"Ключ {n}" in names:
            n += 1
        self.keys.append([f"Ключ {n}", ""])
        self.index = len(self.keys) - 1
        self._fill()
        self.picked.emit()
        self.key_edit.setFocus()

    def remove(self) -> None:
        if len(self.keys) <= 1:
            self.keys, self.index = [["Основной", ""]], 0
        else:
            del self.keys[self.index]
            self.index = min(self.index, len(self.keys) - 1)
        self._fill()
        self.picked.emit()

    def result(self) -> tuple[list, int, bool]:
        """(keys without empty ones, active index among them, auto)."""
        self.keys[self.index][1] = self.key_edit.text().strip()
        kept, active = [], 0
        for i, (name, key) in enumerate(self.keys):
            if key.strip():
                if i == self.index:
                    active = len(kept)
                kept.append([name.strip() or f"Ключ {len(kept) + 1}", key.strip()])
        return kept, active, self.auto.isChecked()
