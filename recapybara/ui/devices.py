from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from recapybara.audio.capture import LOOPBACK, MIC, AudioCapture, Device, list_devices
from recapybara.ui import icons, theme
from recapybara.ui.controls import LevelBar, ToggleSwitch, tool_button


class DevicePanel(QWidget):
    """Pickers for the computer sound (loopback of any output) and the microphone, with a live level test."""

    changed = Signal()

    TITLES = {LOOPBACK: ("Звук компьютера", "Откуда слушать собеседников: наушники, колонки, HDMI…", "speaker"),
              MIC: ("Микрофон", "Ваш голос", "mic")}

    def __init__(self, values: dict, before_refresh=None, parent=None):
        super().__init__(parent)
        self.before_refresh = before_refresh
        self._wanted = {LOOPBACK: values.get("loopback_device", ""), MIC: values.get("mic_device", "")}
        self._tests: dict[str, AudioCapture] = {}
        self.switches: dict[str, ToggleSwitch] = {}
        self.combos: dict[str, QComboBox] = {}
        self.test_btns = {}
        self.bars: dict[str, LevelBar] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        for kind in (LOOPBACK, MIC):
            title, hint, icon_name = self.TITLES[kind]
            color = theme.THEM_COLOR if kind == LOOPBACK else theme.ME_COLOR
            ic = QLabel()
            ic.setPixmap(icons.pixmap(icon_name, color, 18))
            t = QLabel(title)
            t.setStyleSheet("font-weight: 600;")
            h = QLabel(hint)
            h.setObjectName("faint")
            h.setWordWrap(True)  # wraps in a narrow window instead of widening the settings
            sw = ToggleSwitch(values.get(f"{kind}_enabled", True))
            head = QHBoxLayout()
            head.setSpacing(8)
            head.addWidget(ic)
            head.addWidget(t)
            head.addWidget(h, 1)
            head.addWidget(sw)

            combo = QComboBox()
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.setMinimumContentsLength(18)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            test = tool_button("play", "Проверить звук: включите звук или скажите что-нибудь", checkable=True,
                               color=theme.OK, size=16)
            bar = LevelBar(color)
            row = QGridLayout()
            row.setHorizontalSpacing(8)
            row.setVerticalSpacing(6)
            row.addWidget(combo, 0, 0)
            row.addWidget(test, 0, 1)
            row.addWidget(bar, 1, 0, 1, 2)

            lay.addLayout(head)
            lay.addLayout(row)
            sw.toggled.connect(lambda on, k=kind: self._on_enabled(k, on))
            combo.currentIndexChanged.connect(lambda _=0, k=kind: self._on_combo(k))
            test.toggled.connect(lambda on, k=kind: self._toggle_test(k, on))
            self.switches[kind], self.combos[kind], self.test_btns[kind], self.bars[kind] = sw, combo, test, bar

        bottom = QHBoxLayout()
        self.refresh_btn = tool_button("refresh", "Обновить список устройств (если подключили наушники)", size=16)
        self.refresh_btn.setText("  Обновить список")
        self.refresh_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.refresh_btn.clicked.connect(self.refresh)
        bottom.addWidget(self.refresh_btn)
        bottom.addStretch(1)
        lay.addLayout(bottom)
        self.warning = QLabel()
        self.warning.setObjectName("warn")
        self.warning.setWordWrap(True)
        self.warning.hide()
        lay.addWidget(self.warning)

        self.refresh()
        for kind in (LOOPBACK, MIC):
            self._on_enabled(kind, self.switches[kind].isChecked())

    def values(self) -> dict:
        return {
            "loopback_enabled": self.switches[LOOPBACK].isChecked(),
            "loopback_device": self.combos[LOOPBACK].currentData() or "",
            "mic_enabled": self.switches[MIC].isChecked(),
            "mic_device": self.combos[MIC].currentData() or "",
        }

    def load(self, values: dict) -> None:
        """Back to saved values (settings closed without saving)."""
        for kind, prefix in ((LOOPBACK, "loopback"), (MIC, "mic")):
            sw = self.switches[kind]
            if sw.isChecked() != bool(values.get(f"{prefix}_enabled")):
                sw.setChecked(bool(values.get(f"{prefix}_enabled")))
                self._on_enabled(kind, sw.isChecked())
            i = self.combos[kind].findData(values.get(f"{prefix}_device", ""))
            if i >= 0:
                self.combos[kind].setCurrentIndex(i)

    def refresh(self) -> None:
        for kind in (LOOPBACK, MIC):
            if self.combos[kind].count():
                self._wanted[kind] = self.combos[kind].currentData() or ""
        self.stop_tests()
        if self.before_refresh:
            self.before_refresh()
        warnings = []
        try:
            outputs, inputs = list_devices()
        except Exception as e:  # noqa: BLE001
            outputs, inputs = [], []
            warnings.append(f"Не удалось получить список устройств: {e}")
        for kind, devices in ((LOOPBACK, outputs), (MIC, inputs)):
            w = self._populate(kind, devices)
            if w:
                warnings.append(w)
        self.warning.setText("\n".join(warnings))
        self.warning.setVisible(bool(warnings))
        self.changed.emit()

    def _populate(self, kind: str, devices: list[Device]) -> str:
        combo = self.combos[kind]
        combo.blockSignals(True)
        combo.clear()
        default = next((d for d in devices if d.is_default), None)
        combo.addItem(f"По умолчанию · {default.name if default else 'нет'}", "")
        for d in devices:
            combo.addItem(d.name, d.name)
        wanted = self._wanted[kind]
        idx = combo.findData(wanted) if wanted else 0
        warning = ""
        if idx < 0:
            idx = 0
            warning = f"«{wanted}» сейчас не подключено, выбрано устройство по умолчанию."
        if not devices:
            warning = f"{self.TITLES[kind][0]}: не найдено ни одного устройства."
        combo.setCurrentIndex(idx)
        combo.setToolTip(combo.currentText())
        combo.blockSignals(False)
        return warning

    def _on_enabled(self, kind: str, on: bool) -> None:
        self.combos[kind].setEnabled(on)
        self.test_btns[kind].setEnabled(on)
        self.bars[kind].setEnabled(on)
        if not on:
            self.test_btns[kind].setChecked(False)
        self.changed.emit()

    def _on_combo(self, kind: str) -> None:
        self.combos[kind].setToolTip(self.combos[kind].currentText())
        if self.test_btns[kind].isChecked():
            self._toggle_test(kind, False)
            self._toggle_test(kind, True)
        self.changed.emit()

    def _toggle_test(self, kind: str, on: bool) -> None:
        old = self._tests.pop(kind, None)
        if old:
            old.stop()
        self.bars[kind].reset()
        btn = self.test_btns[kind]
        btn.setIcon(icons.icon("stop" if on else "play", theme.ERROR if on else theme.OK, 16))
        if on:
            cap = AudioCapture(kind, self.combos[kind].currentData() or "", parent=self)
            cap.level.connect(self.bars[kind].set_level)
            cap.error.connect(self._show_test_error)
            cap.start()
            self._tests[kind] = cap

    def _show_test_error(self, text: str) -> None:
        self.warning.setText(text)
        self.warning.show()

    def stop_tests(self) -> None:
        for kind in (LOOPBACK, MIC):
            cap = self._tests.pop(kind, None)
            if cap:
                cap.stop()
            try:  # on app teardown the child widgets may already be gone
                btn = self.test_btns[kind]
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.setIcon(icons.icon("play", theme.OK, 16))
                btn.blockSignals(False)
                self.bars[kind].reset()
            except RuntimeError:
                pass

    def hideEvent(self, event) -> None:
        self.stop_tests()
        super().hideEvent(event)
