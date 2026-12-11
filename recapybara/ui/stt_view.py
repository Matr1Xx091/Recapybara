"""Recognition switcher in the session window: a clickable status chip and a card to change the mode and models
on the fly (Groq / PC, Groq model, PC model, how often phrases go to Groq)."""
import time

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from recapybara.core.settings import (CLAUDE_MODELS, GROQ_CHUNKS, GROQ_MODELS, LLM_PROVIDERS, STT_MODES,
                                      WHISPER_MODELS, Settings)
from recapybara.core.keys import key_title
from recapybara.ui import icons, theme
from recapybara.ui.controls import ElidedLabel, Segmented, StatusDot
from recapybara.ui.usage_view import fit_height

MODE_HINTS = {
    "auto": "Groq, а когда кончится бесплатный лимит или пропадёт интернет — ПК. Потом снова Groq.",
    "groq": "Только облако. При исчерпании лимита фразы ждут его восстановления.",
    "local": "Только этот компьютер. Пока модель ПК загружается, работает Groq (если есть ключ).",
}
CHUNK_HINTS = {
    "short": "Фразы уходят каждые 2–6 с: текст появляется быстрее, лимит Groq тратится быстрее.",
    "balanced": "Фразы по 4–8 с, режутся на паузах: быстро и экономно.",
    "long": "Фразы до 15 с: меньше запросов, но текст появляется реже.",
}


def chip_color(text: str, busy: bool) -> str:
    if "недоступно" in text:
        return theme.ERROR
    if busy:
        return theme.WARN
    return theme.OK if ("GPU" in text or text.startswith("Groq")) else theme.MUTED


class SttChip(QWidget):
    """«Groq · large-v3 ▾» in the status row: click opens the switcher."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dot = StatusDot(theme.FAINT)
        self.label = ElidedLabel(min_chars=8)
        self.label.setObjectName("faint")
        self.arrow = QLabel()
        self.arrow.setPixmap(icons.pixmap("down", theme.FAINT, 11, stroke=2.2))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addWidget(self.dot)
        lay.addWidget(self.label)
        lay.addWidget(self.arrow)
        self.full = ""
        self.color = theme.FAINT

    def set(self, text: str, color: str, tip: str = "") -> None:
        self.full = tip or text
        self.color = color
        self.label.setText(text)
        self.dot.set_color(color)
        self.setToolTip(f"{self.full}\nНажмите, чтобы сменить режим или модель")

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


def _label(text: str = "", name: str = "") -> QLabel:
    l = QLabel(text)
    if name:
        l.setObjectName(name)
    return l


class SttPopup(QWidget):
    """Card with the recognition switches; every change applies right away."""

    changed = Signal(str, str, str, str)  # mode, groq model, PC model, chunk preset
    key_picked = Signal(int)  # index in settings.groq_keys

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        card = QFrame()
        card.setObjectName("sttCard")
        card.setStyleSheet(f"QFrame#sttCard {{ background: {theme.SURFACE}; border: 1px solid "
                           f"{theme.BORDER_STRONG}; border-radius: 12px; }}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        b = QVBoxLayout(card)
        b.setContentsMargins(16, 14, 16, 14)
        b.setSpacing(8)
        self.setFixedWidth(400)
        self.hidden_at = 0.0

        b.addWidget(_label("Распознавание речи", "cardTitle"))
        now = QHBoxLayout()
        now.setSpacing(8)
        self.now_dot = StatusDot(theme.FAINT)
        self.now_label = _label()
        self.now_label.setWordWrap(True)
        now.addWidget(self.now_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        now.addWidget(self.now_label, 1)
        nowf = QFrame()
        nowf.setStyleSheet(f"QFrame {{ background: {theme.BG}; border-radius: 8px; }}")
        nowf.setLayout(now)
        now.setContentsMargins(10, 7, 10, 7)
        b.addWidget(nowf)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.mode = Segmented(STT_MODES)
        self.mode_hint = _label("", "faint")
        self.mode_hint.setWordWrap(True)
        self.groq_model = Segmented(GROQ_MODELS)
        self.chunk = Segmented(GROQ_CHUNKS)
        self.chunk_hint = _label("", "faint")
        self.chunk_hint.setWordWrap(True)
        self.local_model = Segmented(WHISPER_MODELS)
        self.key_hint = _label("Ключ Groq не указан: добавьте его в настройках (бесплатно на console.groq.com/keys).",
                               "faint")
        self.key_hint.setWordWrap(True)
        self.key_hint.setStyleSheet(f"color: {theme.WARN};")
        r = 0
        for title, w, hint in (("Где", self.mode, self.mode_hint), ("Groq", self.groq_model, None),
                               ("Отправка", self.chunk, self.chunk_hint), ("Модель ПК", self.local_model, None)):
            grid.addWidget(_label(title, "muted"), r, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(w, r, 1)
            r += 1
            if hint is not None:
                grid.addWidget(hint, r, 1)
                r += 1
        self.groq_keys = QComboBox()
        self.groq_keys.setToolTip("Какой ключ Groq распознаёт. У каждого ключа свои лимиты")
        self.groq_keys_label = _label("Ключ", "muted")
        grid.addWidget(self.groq_keys_label, r, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(self.groq_keys, r, 1)
        self._loading = True
        self._many_keys = False
        self.groq_keys.currentIndexChanged.connect(
            lambda i: None if self._loading or i < 0 else self.key_picked.emit(i))
        grid.setColumnStretch(1, 1)
        b.addLayout(grid)
        b.addWidget(self.key_hint)
        foot = _label("Меняется сразу, без остановки записи. Новая модель ПК загружается в фоне — "
                      "до этого работает прежняя или Groq.", "faint")
        foot.setWordWrap(True)
        b.addWidget(foot)

        for w in (self.mode, self.groq_model, self.chunk, self.local_model):
            w.changed.connect(self._on_change)

    def load(self, s: Settings, engine_text: str, color: str) -> None:
        self.mode.set_value(s.stt_mode)
        self.groq_model.set_value(s.groq_model)
        self.chunk.set_value(s.groq_chunk)
        self.local_model.set_value(s.whisper_model)
        self._has_key = bool(s.groq_api_key)
        self._loading = True
        self.groq_keys.clear()
        for i, (name, key) in enumerate(s.groq_keys):
            self.groq_keys.addItem(key_title(name, key, i))
        self.groq_keys.setCurrentIndex(s.groq_key_active if s.groq_keys else -1)
        self._loading = False
        self._many_keys = len(s.groq_keys) > 1
        self.set_engine(engine_text, color)
        self._update()

    def set_engine(self, text: str, color: str) -> None:
        self.now_label.setText(f"Сейчас: {text}" if text else "Сейчас: —")
        self.now_dot.set_color(color)

    def _update(self) -> None:
        mode = self.mode.value() or "auto"
        self.mode_hint.setText(MODE_HINTS[mode])
        self.chunk_hint.setText(CHUNK_HINTS[self.chunk.value() or "balanced"])
        cloud = mode != "local"
        self.groq_model.setEnabled(cloud and self._has_key)
        self.chunk.setEnabled(self._has_key)
        self.key_hint.setVisible(not self._has_key)
        self.groq_keys.setVisible(self._many_keys)
        self.groq_keys_label.setVisible(self._many_keys)
        self.groq_keys.setEnabled(cloud)
        fit_height(self)

    def _on_change(self) -> None:
        self._update()
        self.changed.emit(self.mode.value(), self.groq_model.value(), self.local_model.value(), self.chunk.value())

    def show_under(self, anchor: QWidget) -> None:
        fit_height(self)
        place_under(self, anchor)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.hidden_at = time.monotonic()


def place_under(popup: QWidget, anchor: QWidget) -> None:
    pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
    screen = anchor.screen().availableGeometry()
    x = max(screen.left() + 4, min(pos.x(), screen.right() - popup.width() - 4))
    y = min(pos.y(), screen.bottom() - popup.height() - 4)
    popup.move(x, y)
    popup.show()


AI_HINTS = {
    "claude": "Claude по вашей подписке через Claude Code: лимиты подписки.",
    "gemini": "Gemini по бесплатному ключу Google AI Studio: свои дневные и минутные лимиты на каждую модель.",
}
EFFORT_TITLES = {"low": "Быстро", "medium": "Баланс", "high": "Тщательно"}


class AiPopup(QWidget):
    """Assistant switcher: Claude Code or Gemini API, the model and the speed; applies right away."""

    changed = Signal(str, str, str)  # provider, model, effort
    key_picked = Signal(int)  # index in settings.gemini_keys

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.hidden_at = 0.0
        self._loading = True
        card = QFrame()
        card.setObjectName("aiCard")
        card.setStyleSheet(f"QFrame#aiCard {{ background: {theme.SURFACE}; border: 1px solid "
                           f"{theme.BORDER_STRONG}; border-radius: 12px; }}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        b = QVBoxLayout(card)
        b.setContentsMargins(16, 14, 16, 14)
        b.setSpacing(8)
        self.setFixedWidth(400)
        b.addWidget(_label("Ассистент", "cardTitle"))
        now = QHBoxLayout()
        now.setContentsMargins(10, 7, 10, 7)
        self.now_dot = StatusDot(theme.FAINT)
        self.now_label = _label()
        self.now_label.setWordWrap(True)
        now.addWidget(self.now_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        now.addWidget(self.now_label, 1)
        nowf = QFrame()
        nowf.setStyleSheet(f"QFrame {{ background: {theme.BG}; border-radius: 8px; }}")
        nowf.setLayout(now)
        b.addWidget(nowf)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.provider = Segmented(LLM_PROVIDERS)
        self.hint = _label("", "faint")
        self.hint.setWordWrap(True)
        self.claude_model = Segmented(CLAUDE_MODELS)
        self.gemini_model = QComboBox()
        self.gemini_model.setMaxVisibleItems(14)
        self.effort = Segmented(EFFORT_TITLES)
        self.key_pick = QComboBox()
        self.key_pick.setToolTip("Какой ключ Gemini отвечает. У каждого ключа свои лимиты")
        self.key_label = _label("Ключ", "muted")
        grid.addWidget(self.key_label, 5, 0)
        grid.addWidget(self.key_pick, 5, 1)
        self.key_pick.currentIndexChanged.connect(
            lambda i: None if self._loading or i < 0 else self.key_picked.emit(i))
        grid.addWidget(_label("Кто", "muted"), 0, 0)
        grid.addWidget(self.provider, 0, 1)
        grid.addWidget(self.hint, 1, 1)
        self.model_label = _label("Модель", "muted")
        grid.addWidget(self.model_label, 2, 0)
        grid.addWidget(self.claude_model, 2, 1)
        grid.addWidget(self.gemini_model, 3, 1)
        grid.addWidget(_label("Скорость", "muted"), 4, 0)
        grid.addWidget(self.effort, 4, 1)
        grid.setColumnStretch(1, 1)
        b.addLayout(grid)
        self.warn = _label("", "faint")
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet(f"color: {theme.WARN};")
        b.addWidget(self.warn)
        foot = _label("Меняется сразу. Новый ассистент получит материалы, скрины и прошлые ответы "
                      "вместе со следующим вопросом.", "faint")
        foot.setWordWrap(True)
        b.addWidget(foot)
        self._loading = False
        self.provider.changed.connect(self._on_change)
        self.claude_model.changed.connect(self._on_change)
        self.effort.changed.connect(self._on_change)
        self.gemini_model.currentIndexChanged.connect(lambda _i: self._on_change())

    def load(self, s: Settings, now_text: str, color: str) -> None:
        self._loading = True
        self._s = s
        self.provider.set_value(s.llm_provider)
        self.claude_model.set_value(s.claude_model)
        self.claude_model.set_hidden(s.claude_hidden)
        self.effort.set_value(s.claude_effort)
        self.gemini_model.clear()
        models = [tuple(m) for m in s.gemini_models] or [(s.gemini_model, s.gemini_model)]
        if s.gemini_model not in [m for m, _ in models]:
            models.insert(0, (s.gemini_model, s.gemini_model))
        for mid, name in models:
            self.gemini_model.addItem(f"{name}  ·  {mid}" if name != mid else mid, mid)
        self.gemini_model.setCurrentIndex(max(0, self.gemini_model.findData(s.gemini_model)))
        self.key_pick.clear()
        for name, key in s.gemini_keys:
            self.key_pick.addItem(f"{name} · …{key[-4:]}" if len(key) > 8 else name)
        self.key_pick.setCurrentIndex(s.gemini_key_active if s.gemini_keys else -1)
        self.now_label.setText(f"Сейчас: {now_text}" if now_text else "Сейчас: —")
        self.now_dot.set_color(color)
        self._loading = False
        self._update()

    def _update(self) -> None:
        p = self.provider.value() or "claude"
        gem = p == "gemini"
        self.hint.setText(AI_HINTS[p])
        self.claude_model.setVisible(not gem)
        self.gemini_model.setVisible(gem)
        many = gem and len(self._s.gemini_keys) > 1
        self.key_pick.setVisible(many)
        self.key_label.setVisible(many)
        warn = ""
        if gem and not self._s.gemini_api_key:
            warn = "Ключ Gemini не указан: добавьте его в настройках (бесплатно на aistudio.google.com/apikey)."
            self.gemini_model.setEnabled(False)
        else:
            self.gemini_model.setEnabled(True)
            if gem and not self._s.gemini_models:
                warn = "Нажмите «Проверить» у ключа Gemini в настройках, чтобы загрузить список моделей."
        self.warn.setText(warn)
        self.warn.setVisible(bool(warn))
        fit_height(self)

    def _on_change(self) -> None:
        if self._loading:
            return
        self._update()
        p = self.provider.value() or "claude"
        model = self.gemini_model.currentData() if p == "gemini" else self.claude_model.value()
        self.changed.emit(p, model or "", self.effort.value())

    def show_under(self, anchor: QWidget) -> None:
        fit_height(self)
        place_under(self, anchor)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.hidden_at = time.monotonic()
