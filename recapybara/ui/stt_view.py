"""Recognition switcher in the session window: a clickable status chip and a card to change the mode and models
on the fly (Groq / PC, Groq model, PC model, how often phrases go to Groq)."""
import time

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from recapybara.core.settings import (CHATGPT_MODELS_DEFAULT, CLAUDE_MODELS, GROQ_CHUNKS, GROQ_MODELS,
                                      LLM_PROVIDERS, WHISPER_MODELS, Settings)
from recapybara.core.keys import key_title
from recapybara.ui import icons, theme
from recapybara.ui.controls import ElidedLabel, Segmented, StatusDot
from recapybara.ui.stt_order import ChainHint, EngineOrder, chain_hint, pinned_hint
from recapybara.ui.usage_view import fit_height

LIVE_CHUNK_HINTS = {
    "short": "Новая строка каждые 3–7 с: коротко, но фразы чаще рвутся посередине.",
    "balanced": "Строки по 5–10 с, режутся на паузах между словами.",
    "long": "Длинные строки до 12 с: меньше разрывов, дольше серый черновик.",
}
CHUNK_HINTS = {
    "short": "Фразы уходят каждые 2–6 с: текст появляется быстрее, лимит Groq тратится быстрее.",
    "balanced": "Фразы по 4–8 с, режутся на паузах: быстро и экономно.",
    "long": "Фразы до 15 с: меньше запросов, но текст появляется реже.",
}


def chip_text(text: str) -> str:
    """A short name for the status chip (the full text goes to the tooltip and the popup)."""
    t = text.replace(" · вручную", "")
    if t.startswith("Gemini Live на паузе"):
        return "Gemini: пауза"
    if t.startswith("Gemini Live недоступен"):
        return "Gemini: нет связи"
    if t.startswith("Gemini"):
        return "Gemini Live"
    if t.startswith("Лимит Groq"):
        return "Groq: лимит"
    if t.startswith("Groq"):
        return "Groq turbo" if "turbo" in t.split(" · ")[1 if " · " in t else 0] else "Groq"
    if t.startswith("ПК ·"):
        parts = t.split(" (")[0].split(" · ")
        return f"ПК · {parts[1]}" if len(parts) > 1 else "ПК"
    if t.startswith("Загрузка модели Whisper"):
        return "ПК: загрузка"
    if t.startswith("Распознавание недоступно"):
        return "Нет распознавания"
    return t.split("…")[0].split(" (")[0]


def chip_color(text: str, busy: bool) -> str:
    if "недоступно" in text:
        return theme.ERROR
    if busy:
        return theme.WARN
    return theme.OK if ("GPU" in text or text.startswith(("Groq", "Gemini ·"))) else theme.MUTED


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
        self.pin = QLabel()
        self.pin.setPixmap(icons.pixmap("pin", theme.ACCENT_HOVER, 12, stroke=2.2))
        self.pin.setToolTip("Выбран вручную")
        self.pin.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addWidget(self.dot)
        lay.addWidget(self.pin)
        lay.addWidget(self.label)
        lay.addWidget(self.arrow)
        self.full = ""
        self.color = theme.FAINT

    def set(self, text: str, color: str, tip: str = "") -> None:
        self.full = tip or text
        self.color = color
        self.pin.setVisible("вручную" in self.full)
        self.label.setText(chip_text(text))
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

    changed = Signal(list, list, str, str, str, str)  # order, off, Groq model, PC model, Groq chunking, Gemini lines
    pinned = Signal(str)  # a way picked by hand for now ("" — back to the order)  # mode, groq model, PC model, chunk preset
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
        self.order = EngineOrder(pinnable=True)
        self.order.pinned.connect(self._on_pinned)
        self.live_chunk = Segmented(GROQ_CHUNKS)
        self.live_chunk.setToolTip("Как часто Gemini Live начинает новую строку в транскрипте")
        self.live_chunk_hint = _label("", "faint")
        self.live_chunk_hint.setWordWrap(True)
        self.mode_hint = ChainHint()
        self.groq_model = Segmented(GROQ_MODELS)
        self.chunk = Segmented(GROQ_CHUNKS)
        self.chunk_hint = _label("", "faint")
        self.chunk_hint.setWordWrap(True)
        self.local_model = Segmented(WHISPER_MODELS)
        self.key_hint = _label("Ключ Groq не указан: добавьте его в настройках (бесплатно на console.groq.com/keys).",
                               "faint")
        self.live_hint = _label("Ключ Gemini не указан: Gemini Live работает по ключу Gemini из настроек "
                                "(«Ассистент» → Gemini API, бесплатно на aistudio.google.com/apikey).", "faint")
        self.live_hint.setWordWrap(True)
        self.live_hint.setStyleSheet(f"color: {theme.WARN};")
        self.key_hint.setWordWrap(True)
        self.key_hint.setStyleSheet(f"color: {theme.WARN};")
        b.addWidget(self.order)
        b.addWidget(self.mode_hint)
        b.addSpacing(2)
        r = 0
        for title, w, hint in (("Строки Gemini", self.live_chunk, self.live_chunk_hint), ("Groq", self.groq_model, None),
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
        b.addWidget(self.live_hint)
        foot = _label("Меняется сразу, без остановки записи. Новая модель ПК загружается в фоне — "
                      "до этого работает прежняя или Groq.", "faint")
        foot.setWordWrap(True)
        b.addWidget(foot)

        for w in (self.order, self.groq_model, self.chunk, self.local_model, self.live_chunk):
            w.changed.connect(self._on_change)

    def load(self, s: Settings, engine_text: str, color: str, pinned: str = "") -> None:
        self.order.set_pinned(pinned)
        self.order.set_state(s.stt_order, s.stt_off)
        self.live_chunk.set_value(s.live_chunk)
        self.groq_model.set_value(s.groq_model)
        self.chunk.set_value(s.groq_chunk)
        self.local_model.set_value(s.whisper_model)
        self._has_key = bool(s.groq_api_key)
        self._has_gemini = bool(s.gemini_api_key)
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
        self._engine_text = text
        if hasattr(self, "_has_key"):
            self._update_status()

    def _update_status(self) -> None:
        """On the cards: which one recognises right now, and whose key is missing."""
        text = getattr(self, "_engine_text", "")
        now = "gemini" if text.startswith("Gemini ·") else "groq" if text.startswith("Groq") else \
            "local" if text.startswith("ПК") else ""
        chain = self.order.chain()
        for k, has in (("gemini", self._has_gemini), ("groq", self._has_key), ("local", True)):
            if not has:
                self.order.set_status(k, "нет ключа", theme.WARN if k in chain else theme.FAINT)
            elif k == now and k in chain:
                self.order.set_status(k, "сейчас", theme.OK)
            else:
                self.order.set_status(k)

    def _update(self) -> None:
        chain = self.order.chain()
        pinned = self.order.pinned_key
        self.mode_hint.setText(pinned_hint(pinned) if pinned else chain_hint(chain))
        self.chunk_hint.setText(CHUNK_HINTS[self.chunk.value() or "balanced"])
        self.live_chunk_hint.setText(LIVE_CHUNK_HINTS[self.live_chunk.value() or "balanced"])
        self.live_chunk.setEnabled("gemini" in chain)
        cloud = "groq" in chain
        self.groq_model.setEnabled(cloud and self._has_key)
        self.chunk.setEnabled(cloud and self._has_key)
        self.key_hint.setVisible(False)  # «нет ключа» is on the Groq card now
        self.live_hint.setVisible("gemini" in chain and not self._has_gemini)
        self.groq_keys.setVisible(self._many_keys)
        self.groq_keys_label.setVisible(self._many_keys)
        self.groq_keys.setEnabled(cloud)
        self._update_status()
        fit_height(self)

    def _on_change(self) -> None:
        self._update()
        self.changed.emit(self.order.order(), self.order.off(), self.groq_model.value(), self.local_model.value(),
                          self.chunk.value(), self.live_chunk.value())

    def _on_pinned(self, key: str) -> None:
        self._update()
        self.pinned.emit(key)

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
    "chatgpt": "ChatGPT по вашей подписке через Codex: лимиты подписки на 5 часов и на неделю.",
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
        self.chatgpt_model = QComboBox()
        self.chatgpt_model.setMaxVisibleItems(14)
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
        grid.addWidget(self.chatgpt_model, 2, 1)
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
        self.chatgpt_model.currentIndexChanged.connect(lambda _i: self._on_change())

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
        self.chatgpt_model.clear()
        cx = [tuple(m) for m in s.chatgpt_models] or [tuple(m) for m in CHATGPT_MODELS_DEFAULT]
        if s.chatgpt_model not in [m for m, _ in cx]:
            cx.insert(0, (s.chatgpt_model, s.chatgpt_model))
        for mid, name in cx:
            self.chatgpt_model.addItem(name if name != mid else mid, mid)
            self.chatgpt_model.setItemData(self.chatgpt_model.count() - 1, mid, Qt.ItemDataRole.ToolTipRole)
        self.chatgpt_model.setCurrentIndex(max(0, self.chatgpt_model.findData(s.chatgpt_model)))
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
        self.claude_model.setVisible(p == "claude")
        self.gemini_model.setVisible(gem)
        self.chatgpt_model.setVisible(p == "chatgpt")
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
        model = {"gemini": self.gemini_model.currentData(), "chatgpt": self.chatgpt_model.currentData()}.get(
            p, self.claude_model.value())
        self.changed.emit(p, model or "", self.effort.value())

    def show_under(self, anchor: QWidget) -> None:
        fit_height(self)
        place_under(self, anchor)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.hidden_at = time.monotonic()
