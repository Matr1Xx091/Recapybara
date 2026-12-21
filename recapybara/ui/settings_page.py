import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtCore import QEasingCurve, QPropertyAnimation
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget)

from recapybara.claude import cli as claude_cli
from recapybara.claude import chatgpt as chatgpt_api
from recapybara.audio.groq_stt import GroqClient, GroqError
from recapybara.claude import gemini as gemini_api
from recapybara.core import usage as usage_mod
from recapybara.core.settings import (ANSWER_LANGUAGES, CHATGPT_MODELS_DEFAULT, CLAUDE_MODELS, DOCK_POSITIONS,
                                      EFFORTS, GROQ_CHUNKS,
                                      GEMINI_TIER_INFO, GEMINI_TIERS, GROQ_MODELS, LANGUAGES, LLM_PROVIDERS,
                                      WHISPER_MODELS, WINDOW_MODES, Settings)
from recapybara.core.questions import AUTO_SOURCES
from recapybara.ui import icons, theme
from recapybara.ui.stt_order import ChainHint, EngineOrder, chain_hint
from recapybara.ui.stt_view import LIVE_CHUNK_HINTS
from recapybara.ui.controls import Card, HintLabel, Segmented, StatusDot, SwitchRow, tool_button
from recapybara.ui.devices import DevicePanel
from recapybara.ui.key_ring import KeyRing
from recapybara.ui.materials_panel import MaterialsPanel
from recapybara.ui.tg_card import TelegramCard

WHISPER_HINTS = {
    "tiny": "Самая быстрая, точность низкая.",
    "base": "Быстрая, точность средняя.",
    "small": "Оптимум для GTX 1650: быстро и точно.",
    "medium": "Точнее small, но медленнее. Занимает ≈1,5 ГБ видеопамяти.",
    "large-v3-turbo": "Самая точная для терминов и формул (≈1,1 ГБ видеопамяти), но фраза появляется "
                      "≈1–2 с позже. Первый запуск скачивает ≈1,6 ГБ.",
}
GROQ_HINT = ('Бесплатный ключ: <a href="https://console.groq.com/keys" style="color:#9aa4ff">console.groq.com/keys</a>'
             ' (вход через Google). Бесплатного лимита хватает на несколько часов речи в день; точные цифры '
             'в console.groq.com/settings/limits. Звук фраз отправляется в Groq.')
GEMINI_HINT = ('Бесплатный ключ: <a href="https://aistudio.google.com/apikey" style="color:#9aa4ff">'
               'aistudio.google.com/apikey</a> (вход через Google).')
PROVIDER_HINTS = {
    "claude": "Claude через Claude Code по вашей подписке: без ключей, лимиты подписки.",
    "gemini": "Gemini через бесплатный ключ Google AI Studio: полностью заменяет Claude — ответы, материалы, "
              "скрины и умные формулы. Менять можно и во время лекции.",
    "chatgpt": "ChatGPT по вашей подписке (Plus и выше) через Codex от OpenAI: без ключей, лимиты подписки "
               "на 5 часов и на неделю. Ответы, материалы, скрины и умные формулы.",
}
CHATGPT_HINTS = (  # by the model family, from the lightest to the strongest
    ("luna", "Luna — самая быстрая и экономная: по подписке Plus хватает на сотни ответов за 5 часов."),
    ("terra", "Terra — быстрая и точная: хороший выбор для лекций, лимита Plus хватает надолго."),
    ("sol", "Sol — умнее для задач, лимит подписки тратится заметно быстрее."),
    ("astra", "Astra — самая сильная модель, лимит подписки Plus тратится быстрее всего."),
)


def chatgpt_hint(mid: str) -> str:
    return next((t for k, t in CHATGPT_HINTS if k in (mid or "").lower()), "")
EFFORT_HINTS = {
    "low": "Отвечает быстрее всего. Для коротких вопросов на лекции.",
    "medium": "Думает дольше, лучше для задач.",
    "high": "Максимально тщательно, ответ дольше.",
}
HOTKEY_TITLES = {"speech": "Ответить по речи", "screen": "Ответить по экрану", "both": "По речи и экрану",
                 "snap": "Скрин в контекст", "pause": "Пауза / продолжить", "toggle": "Показать / скрыть окно"}


def _form() -> QFormLayout:
    f = QFormLayout()
    f.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    f.setHorizontalSpacing(14)
    f.setVerticalSpacing(10)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    # in the narrow session window a wide field goes under its title instead of widening the window
    f.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    return f


def _shrinkable(combo: QComboBox, chars: int = 12) -> QComboBox:
    """A long item must not widen the narrow session window: the closed box elides, the open list shows all."""
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(chars)
    combo.view().setTextElideMode(Qt.TextElideMode.ElideNone)
    return combo


def _fit_popup(combo: QComboBox) -> None:
    fm = combo.fontMetrics()
    widest = max((fm.horizontalAdvance(combo.itemText(i)) for i in range(combo.count())), default=0)
    combo.view().setMinimumWidth(min(widest + 40, 520))


def _model_title(mid: str, name: str) -> str:
    return name if name and name != mid else mid


def _label(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("muted")
    l.setMinimumWidth(110)  # one label column width in every card
    return l


class SettingsPage(QScrollArea):
    opacity_preview = Signal(float)
    _status = Signal(str, str)
    _cx_status = Signal(dict)
    _live_status = Signal(bool, str)
    chatgpt_checked = Signal(dict)  # the window keeps the plan and the subscription windows
    _groq_status = Signal(bool, str)
    _gemini_status = Signal(bool, str, list)
    window_pref = Signal(str, bool)  # applied right away: hide_taskbar / plain_cursor
    test_models = Signal()  # «Тест моделей»: the window runs it in its overlay

    def __init__(self, settings: Settings, before_refresh=None, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        s = settings
        self.claude_state = "checking"
        self.chatgpt_state = "unknown"
        self._status.connect(self._apply_status)
        self._cx_status.connect(self._apply_cx_status)
        self._live_status.connect(self._apply_live_status)
        self._groq_status.connect(self._apply_groq_status)
        self._gemini_status.connect(self._apply_gemini_status)

        # sound
        audio = Card("Звук", icon_name="speaker")
        self.devices = DevicePanel({"loopback_enabled": s.loopback_enabled, "loopback_device": s.loopback_device,
                                    "mic_enabled": s.mic_enabled, "mic_device": s.mic_device},
                                   before_refresh=before_refresh)
        audio.body.addWidget(self.devices)

        # materials
        mats = Card("Материалы", "Отмеченные файлы и прошлые лекции ассистент изучит один раз в начале сессии и "
                                 "будет на них опираться: конспекты, слайды, методички, задачи.", icon_name="book")
        self.materials = MaterialsPanel(s.materials_dir, s.materials_selected, s.materials_recent,
                                        s.transcript_dir, s.lectures_selected)
        mats.body.addWidget(self.materials)

        # assistant: Claude Code or Gemini API
        claude = Card("Ассистент", icon_name="message")
        self.provider = Segmented(LLM_PROVIDERS)
        self.provider.set_value(s.llm_provider)
        self.provider_hint = HintLabel()
        claude.body.addWidget(self.provider)
        claude.body.addWidget(self.provider_hint)
        self.status_dot = StatusDot()
        self.status_label = QLabel("Проверяю…")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.check_btn = QPushButton("Проверить")
        self.check_btn.clicked.connect(self.check_claude)
        st = QHBoxLayout()
        st.setSpacing(8)
        st.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        st.addWidget(self.status_label, 1, Qt.AlignmentFlag.AlignVCenter)
        st.addWidget(self.check_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.claude_box = QWidget()
        cb = QVBoxLayout(self.claude_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(10)
        cb.addLayout(st)
        fc = _form()
        self.claude_model = Segmented(CLAUDE_MODELS)
        self.claude_model.set_value(s.claude_model)
        self.claude_model.set_hidden(s.claude_hidden)
        self._claude_hidden = list(s.claude_hidden)
        fc.addRow(_label("Модель"), self.claude_model)
        cb.addLayout(fc)
        claude.body.addWidget(self.claude_box)

        self.gemini_box = QWidget()
        gb = QVBoxLayout(self.gemini_box)
        gb.setContentsMargins(0, 0, 0, 0)
        gb.setSpacing(8)
        fg = _form()
        # several keys (each AI Studio project has its own limits): pick one, name it, add or remove
        self._keys: list[list[str]] = [list(k) for k in s.gemini_keys] or [["Основной", s.gemini_api_key]]
        self._key_i = min(s.gemini_key_active, len(self._keys) - 1)
        self.key_pick = _shrinkable(QComboBox(), 10)
        self.key_pick.setToolTip("Какой ключ сейчас отвечает. У каждого ключа (проекта в AI Studio) свои лимиты")
        self.key_add = tool_button("plus", "Добавить ещё один ключ", size=15)
        self.key_del = tool_button("trash", "Удалить этот ключ", size=15)
        self.key_add.clicked.connect(self._add_key)
        self.key_del.clicked.connect(self._del_key)
        kp = QHBoxLayout()
        kp.setSpacing(6)
        kp.addWidget(self.key_pick, 1)
        kp.addWidget(self.key_add)
        kp.addWidget(self.key_del)
        self.key_name = QLineEdit()
        self.key_name.setPlaceholderText("Например: Учёба, Запасной…")
        self.key_name.setMaxLength(30)
        self.key_name.textEdited.connect(self._on_key_name)
        self.gemini_auto_key = SwitchRow("Переключать ключи автоматически", s.gemini_auto_key,
                                         "Когда у ключа заканчивается лимит, вопрос сам уходит следующему ключу.")
        self.gemini_key = QLineEdit(self._keys[self._key_i][1])
        self.gemini_key.textEdited.connect(self._on_key_text)
        self.gemini_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key.setPlaceholderText("AIza…")
        self.gemini_key.setToolTip("Ключ хранится в settings.json рядом с программой")
        self.gemini_dot = StatusDot()
        self.gemini_dot.set_color(theme.FAINT)
        self.gemini_check = QPushButton("Проверить")
        self.gemini_check.setToolTip("Проверить ключ и загрузить список доступных моделей")
        self.gemini_check.clicked.connect(self.check_gemini)
        gk = QHBoxLayout()
        gk.setSpacing(8)
        gk.addWidget(self.gemini_key, 1)
        gk.addWidget(self.gemini_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        gk.addWidget(self.gemini_check)
        self.gemini_info = HintLabel(GEMINI_HINT)
        self.gemini_info.setOpenExternalLinks(True)
        # plan: Google has no API that tells it, so «Авто» guesses from limit errors and the user can pick it
        self.gemini_tier = Segmented(GEMINI_TIERS)
        self.gemini_tier.set_value(s.gemini_tier)
        self.gemini_tier_hint = HintLabel()
        self.gemini_tier_hint.setOpenExternalLinks(True)
        self._detected_tier = ""
        self._stale: list = []
        self._gemini_models = [list(m) for m in s.gemini_models]
        self.gemini_model = _shrinkable(QComboBox())
        self.gemini_model.setMaxVisibleItems(14)
        self.gemini_model_hint = HintLabel()
        self.gemini_model_hint.setOpenExternalLinks(True)
        self._fill_gemini_models(s.gemini_models, s.gemini_model)
        fg.addRow(_label("Ключи"), kp)
        fg.addRow(_label("Название"), self.key_name)
        fg.addRow(_label("Ключ Gemini"), gk)
        fg.addRow("", self.gemini_info)
        fg.addRow(self.gemini_auto_key)
        self.key_pick.currentIndexChanged.connect(self._on_key_pick)
        self._fill_keys()
        fg.addRow(_label("План"), self.gemini_tier)
        fg.addRow("", self.gemini_tier_hint)
        fg.addRow(_label("Модель"), self.gemini_model)
        fg.addRow("", self.gemini_model_hint)
        self.gemini_tier.changed.connect(self._on_tier_changed)
        self.gemini_model.currentIndexChanged.connect(
            lambda: (self.gemini_model.setToolTip(self.gemini_model.currentData() or ""), self._update_model_hint()))
        self._update_tier_hint()
        gb.addLayout(fg)
        claude.body.addWidget(self.gemini_box)

        # ChatGPT: the subscription through Codex (no keys): login state, plan and the model
        self.chatgpt_box = QWidget()
        xb = QVBoxLayout(self.chatgpt_box)
        xb.setContentsMargins(0, 0, 0, 0)
        xb.setSpacing(10)
        self.cx_dot = StatusDot()
        self.cx_dot.set_color(theme.FAINT)
        self.cx_label = QLabel("Нажмите «Проверить», чтобы найти Codex и вход в ChatGPT")
        self.cx_label.setWordWrap(True)
        self.cx_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cx_login = QPushButton("Войти")
        self.cx_login.setToolTip("Откроется окно Codex и браузер: войдите в аккаунт ChatGPT с подпиской")
        self.cx_login.clicked.connect(self._chatgpt_login)
        self.cx_login.hide()
        self.cx_check = QPushButton("Проверить")
        self.cx_check.setToolTip("Найти Codex, проверить вход и загрузить список моделей вашей подписки")
        self.cx_check.clicked.connect(self.check_chatgpt)
        xr = QHBoxLayout()
        xr.setSpacing(8)
        xr.addWidget(self.cx_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        xr.addWidget(self.cx_label, 1, Qt.AlignmentFlag.AlignVCenter)
        xr.addWidget(self.cx_login, 0, Qt.AlignmentFlag.AlignVCenter)
        xr.addWidget(self.cx_check, 0, Qt.AlignmentFlag.AlignVCenter)
        xb.addLayout(xr)
        fx = _form()
        self._cx_models = [list(m) for m in s.chatgpt_models] or [list(m) for m in CHATGPT_MODELS_DEFAULT]
        self.chatgpt_model = _shrinkable(QComboBox())
        self.chatgpt_model.setMaxVisibleItems(14)
        self.chatgpt_hint = HintLabel()
        self._fill_cx_models(self.chatgpt_model, s.chatgpt_model)
        self.chatgpt_model.currentIndexChanged.connect(
            lambda: self.chatgpt_hint.setText(chatgpt_hint(self.chatgpt_model.currentData() or "")))
        self.chatgpt_hint.setText(chatgpt_hint(s.chatgpt_model))
        fx.addRow(_label("Модель"), self.chatgpt_model)
        fx.addRow("", self.chatgpt_hint)
        xb.addLayout(fx)
        claude.body.addWidget(self.chatgpt_box)
        # for every assistant: charts, diagrams, drawings and Python plots drawn right in the answer
        self.provider.changed.connect(self._update_provider)

        f = _form()
        self.effort = Segmented(EFFORTS)
        self.effort.set_value(s.claude_effort)
        self.effort_hint = HintLabel()
        self.effort.changed.connect(lambda: self.effort_hint.setText(EFFORT_HINTS[self.effort.value()]))
        self.effort_hint.setText(EFFORT_HINTS[s.claude_effort])
        self.answer_lang = QComboBox()
        for code, name in ANSWER_LANGUAGES.items():
            self.answer_lang.addItem(name, code)
        self.answer_lang.setCurrentIndex(max(0, self.answer_lang.findData(s.answer_language)))
        self.context = QPlainTextEdit(s.context)
        self.context.setPlaceholderText("Например: Я студент, лекция по теории информации, отвечай коротко и по делу.")
        self.context.setFixedHeight(76)
        f.addRow(_label("Скорость"), self.effort)
        f.addRow("", self.effort_hint)
        claude.body.addLayout(f)
        # one real request to every model: who answers, how fast, at what cost; broken ones leave the lists
        self.test_btn = QPushButton(" Тест моделей")
        self.test_btn.setIcon(icons.icon("layers", theme.ACCENT, 16))
        self.test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_btn.setToolTip("Всем моделям Claude, Gemini и Groq сразу уходит короткий настоящий запрос")
        self.test_btn.clicked.connect(self.test_models)
        test_hint = HintLabel("Настоящий запрос каждой модели: время ответа, сам ответ и расход. "
                              "Неработающие модели уберутся из списков.")
        tr = QHBoxLayout()
        tr.setSpacing(10)
        tr.addWidget(self.test_btn, 0, Qt.AlignmentFlag.AlignTop)
        tr.addWidget(test_hint, 1)
        claude.body.addLayout(tr)

        # answers: what the assistant answers, how and when
        answers = Card("Ответы", icon_name="send")
        fa = _form()
        fa.addRow(_label("Язык ответа"), self.answer_lang)
        fa.addRow(_label("Инструкция"), self.context)
        answers.body.addLayout(fa)
        self.auto_answer = SwitchRow("Автоответ на вопросы", s.auto_answer,
                                     "Когда в транскрипте звучит вопрос, ассистент отвечает сам, без нажатия кнопки: "
                                     "ждёт паузы, чтобы дослушать вопрос до конца.")
        answers.body.addWidget(self.auto_answer)
        self.auto_box = QWidget()
        self.auto_box.setObjectName("autoBox")
        self.auto_box.setStyleSheet(f"QWidget#autoBox {{ border-left: 2px solid {theme.ACCENT_SOFT}; }}")
        fb2 = _form()
        fb2.setContentsMargins(12, 2, 0, 2)
        self.auto_source = Segmented(AUTO_SOURCES)
        self.auto_source.set_value(s.auto_answer_source)
        self.auto_hint = HintLabel()
        self.auto_source.changed.connect(self._update_auto_hint)
        fb2.addRow(_label("Чьи вопросы"), self.auto_source)
        fb2.addRow("", self.auto_hint)
        self.auto_box.setLayout(fb2)
        answers.body.addWidget(self.auto_box)
        self.auto_answer.toggled.connect(self.auto_box.setVisible)
        self.auto_box.setVisible(s.auto_answer)
        self._update_auto_hint()
        self.answer_graphics = SwitchRow("Рисунки в ответах", s.answer_graphics,
                                         "Ассистент рисует графики функций, диаграммы, схемы и чертежи прямо в окне "
                                         "ответа, когда это помогает понять. Клик по рисунку открывает его крупно.")
        answers.body.addWidget(self.answer_graphics)
        self.justify = SwitchRow("Выравнивать текст по ширине", s.answer_justify,
                                 "Строки ответа растянуты от края до края, как в книге. Выключите, чтобы строки "
                                 "заканчивались неровно справа, как раньше. Действует и в экспорте PDF.")
        self.justify.toggled.connect(lambda v: self.window_pref.emit("answer_justify", v))
        answers.body.addWidget(self.justify)
        self.shot_open = SwitchRow("Открывать скрин двойным кликом", s.shot_open,
                                   "Двойной клик по скрину в ленте под полем вопроса открывает его крупно, как "
                                   "рисунок: масштаб колесом, сдвиг, стрелки листают скрины, «Копировать» и "
                                   "«Сохранить». Одиночный клик, как и раньше, выбирает, уйдёт ли скрин с вопросом.")
        answers.body.addWidget(self.shot_open)

        # recognition
        rec = Card("Распознавание речи", icon_name="list")
        f2 = _form()
        self._rec_form = f2
        self.stt_order = EngineOrder()
        self.stt_order.set_state(s.stt_order, s.stt_off)
        self.stt_mode_hint = ChainHint()
        self.groq_key = QLineEdit(s.groq_api_key)
        self.groq_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.groq_key.setPlaceholderText("gsk_…")
        self.groq_key.setToolTip("Ключ хранится в settings.json рядом с программой")
        self.groq_check = QPushButton("Проверить")
        self.groq_check.clicked.connect(self.check_groq)
        self.groq_dot = StatusDot()
        self.groq_dot.set_color(theme.FAINT)
        gk = QHBoxLayout()
        gk.setSpacing(8)
        gk.addWidget(self.groq_key, 1)
        gk.addWidget(self.groq_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        gk.addWidget(self.groq_check)
        self.groq_info = HintLabel(GROQ_HINT)
        self.groq_info.setOpenExternalLinks(True)
        self.groq_model = Segmented(GROQ_MODELS)
        self.groq_model.set_value(s.groq_model)
        self.groq_chunk = Segmented(GROQ_CHUNKS)
        self.groq_chunk.set_value(s.groq_chunk)
        self.groq_chunk.setToolTip("Как часто фразы уходят в Groq. Чаще — текст появляется быстрее, "
                                   "но лимит расходуется быстрее")
        self.stt_order.changed.connect(self._update_stt_mode)
        f2.addRow(_label("Порядок"), self.stt_order)
        f2.addRow("", self.stt_mode_hint)
        self.live_dot = StatusDot()
        self.live_dot.set_color(theme.FAINT)
        self.live_label = QLabel("Модель Gemini Transcribe Live 1, ключ Gemini из «Ассистента»")
        self.live_label.setObjectName("muted")
        self.live_label.setWordWrap(True)
        self.live_check = QPushButton("Проверить")
        self.live_check.setToolTip("Открыть поток Gemini Live с ключом Gemini (звук не отправляется)")
        self.live_check.clicked.connect(self.check_live)
        self.live_row = QWidget()
        lr = QHBoxLayout(self.live_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(8)
        lr.addWidget(self.live_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        lr.addWidget(self.live_label, 1, Qt.AlignmentFlag.AlignVCenter)
        lr.addWidget(self.live_check, 0, Qt.AlignmentFlag.AlignVCenter)
        self._live_label_title = _label("Gemini Live")
        f2.addRow(self._live_label_title, self.live_row)
        self.live_chunk = Segmented(GROQ_CHUNKS)
        self.live_chunk.set_value(s.live_chunk)
        self.live_chunk.setToolTip("Как часто Gemini Live начинает новую строку в транскрипте")
        self.live_chunk_hint = HintLabel()
        self.live_chunk.changed.connect(self._update_live_chunk)
        self._live_chunk_title = _label("Строки Gemini")
        f2.addRow(self._live_chunk_title, self.live_chunk)
        f2.addRow("", self.live_chunk_hint)
        self._groq_key_row = gk
        self.groq_ring = KeyRing(self.groq_key, "Groq", "Когда у ключа заканчивается бесплатный лимит, распознавание "
                                 "сразу продолжает следующий ключ — без перехода на ПК.", self)
        self.groq_ring.load(s.groq_keys, s.groq_key_active, s.groq_auto_key, s.groq_api_key)
        self.groq_ring.picked.connect(lambda: (self.groq_dot.set_color(theme.FAINT), self.groq_dot.setToolTip("")))
        self._groq_rows = [(_label("Ключи"), self.groq_ring.pick_row), (_label("Название"), self.groq_ring.name)]
        for lab, field in self._groq_rows:
            f2.addRow(lab, field)
        f2.addRow(_label("Ключ Groq"), gk)
        f2.addRow("", self.groq_info)
        f2.addRow(self.groq_ring.auto)
        f2.addRow(_label("Модель Groq"), self.groq_model)
        f2.addRow(_label("Отправка в Groq"), self.groq_chunk)
        self.whisper = Segmented(WHISPER_MODELS)
        self.whisper.set_value(s.whisper_model)
        self.whisper_hint = HintLabel()
        self.whisper.changed.connect(self._update_whisper_hint)
        self.langs = Segmented(LANGUAGES, exclusive=False)
        self.langs.set_values(s.languages)
        lh = HintLabel("Отмеченные языки Whisper различает сам, но путает украинский и русский. Если лекции на одном "
                    "языке, оставьте только его — так точнее всего.")
        f2.addRow(_label("Модель на ПК"), self.whisper)
        f2.addRow("", self.whisper_hint)
        f2.addRow(_label("Языки"), self.langs)
        f2.addRow("", lh)
        rec.body.addLayout(f2)
        self.terms = QLineEdit(s.stt_terms)
        self.terms.setPlaceholderText("Коші-Рімана, аналітична функція, якобіан…")
        self.terms.setToolTip("Слова, имена и термины лекции: Whisper будет распознавать их точнее")
        f2.addRow(_label("Термины"), self.terms)
        self.math_speech = SwitchRow("Математика в речи", s.math_speech,
                                     "Подсказывает Whisper математические слова и предыдущие фразы.")
        self.math_formulas = SwitchRow("Умные формулы в транскрипте", s.math_formulas,
                                       "Фразы с математикой через ≈1,5 с переписываются в формулы и исправляются "
                                       "ошибки распознавания выбранным ассистентом. Эти формулы он получает и при "
                                       "вопросах.")
        rec.body.addWidget(self.math_speech)
        rec.body.addWidget(self.math_formulas)
        # model for the formulas: slides out under the switch only while it is on
        self.formula_box = QWidget()
        self.formula_box.setObjectName("formulaBox")
        self.formula_box.setStyleSheet(f"QWidget#formulaBox {{ border-left: 2px solid {theme.ACCENT_SOFT}; }}")
        fb = _form()
        fb.setContentsMargins(12, 2, 0, 2)
        self.formula_claude = Segmented(CLAUDE_MODELS)
        self.formula_claude.set_value(s.formula_model_claude)
        self.formula_gemini = _shrinkable(QComboBox())
        self.formula_gemini.setMaxVisibleItems(14)
        self.formula_chatgpt = _shrinkable(QComboBox())
        self.formula_chatgpt.setMaxVisibleItems(14)
        self._fill_cx_models(self.formula_chatgpt, s.formula_model_chatgpt)
        self.formula_chatgpt.currentIndexChanged.connect(self._update_formula_hint)
        self.formula_hint = HintLabel()
        fm = QVBoxLayout()
        fm.setSpacing(0)
        fm.addWidget(self.formula_claude)
        fm.addWidget(self.formula_gemini)
        fm.addWidget(self.formula_chatgpt)
        fb.addRow(_label("Модель формул"), fm)
        fb.addRow("", self.formula_hint)
        self.formula_box.setLayout(fb)
        self._fill_formula_models(s.formula_model_gemini)
        self.formula_claude.changed.connect(self._update_formula_hint)
        self.formula_gemini.currentIndexChanged.connect(self._update_formula_hint)
        rec.body.addWidget(self.formula_box)
        self._formula_anim = QPropertyAnimation(self.formula_box, b"maximumHeight", self)
        self._formula_anim.setDuration(180)
        self._formula_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.math_formulas.toggled.connect(lambda on: self._show_formula_box(on, animate=True))
        self._show_formula_box(s.math_formulas, animate=False)
        self._update_whisper_hint()
        for edit in (self.gemini_key, self.groq_key):
            edit.textChanged.connect(self._update_engine_status)
        self.whisper.changed.connect(self._update_engine_status)
        self._update_stt_mode()
        self._update_provider()

        # window
        win = Card("Окно", icon_name="monitor")
        fw = _form()
        self.win_mode = Segmented(WINDOW_MODES)
        self.win_mode.set_value(s.window_mode)
        self.dock_pos = QComboBox()
        for code, name in DOCK_POSITIONS.items():
            self.dock_pos.addItem(name, code)
        self.dock_pos.setCurrentIndex(max(0, self.dock_pos.findData(s.dock_position)))
        self.mode_hint = HintLabel()
        self._win_form = fw
        fw.addRow(_label("Окно сессии"), self.win_mode)
        fw.addRow("", self.mode_hint)
        fw.addRow(_label("Где стоит"), self.dock_pos)
        self.bubble = SwitchRow("Значок возврата", s.show_bubble,
                                "Когда закреплённое окно свёрнуто, на экране остаётся маленький значок: "
                                "нажмите на него, чтобы открыть окно. Значок можно перетащить.")
        self.win_mode.changed.connect(self._update_mode_hint)
        self._update_mode_hint()
        win.body.addLayout(fw)
        win.body.addWidget(self.bubble)
        self.on_top = SwitchRow("Поверх всех окон", s.always_on_top)
        self.hide_cap = SwitchRow("Невидимо для демонстрации экрана", s.hide_from_capture,
                                  "Собеседники в Zoom/Teams/Meet не увидят окно, даже если вы показываете экран.")
        self.show_answer = SwitchRow("Показывать окно при ответе", s.show_on_answer,
                                     "Если окно свёрнуто, оно всплывёт с ответом, не забирая фокус у собрания.")
        self.to_tray = SwitchRow("Сворачивать в трей при закрытии", s.close_to_tray,
                                 "Крестик прячет окно в трей, программа продолжает слушать.")
        self.save_tr = SwitchRow("Сохранять транскрипт в файл", s.save_transcript, s.transcript_dir)
        self.hide_taskbar = SwitchRow("Без значка на панели задач", s.hide_taskbar,
                                      "Окно не появляется на панели задач и в Alt+Tab. Открыть его можно "
                                      "иконкой в трее, значком возврата или горячей клавишей.")
        self.plain_cursor = SwitchRow("Обычный указатель мыши", s.plain_cursor,
                                      "Над окном программы указатель всегда остаётся стрелкой: не превращается "
                                      "в руку над кнопками и в курсор над текстом. Удобно при показе экрана.")
        self.hide_taskbar.toggled.connect(lambda v: self.window_pref.emit("hide_taskbar", v))
        self.plain_cursor.toggled.connect(lambda v: self.window_pref.emit("plain_cursor", v))
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(40, 100)
        self.opacity.setValue(round(s.opacity * 100))
        self.opacity_value = QLabel(f"{self.opacity.value()}%")
        self.opacity_value.setObjectName("muted")
        self.opacity_value.setFixedWidth(40)
        self.opacity.valueChanged.connect(self._on_opacity)
        op = QHBoxLayout()
        op.addWidget(_label("Непрозрачность"))
        op.addWidget(self.opacity, 1)
        op.addWidget(self.opacity_value)
        for w in (self.on_top, self.hide_taskbar):
            win.body.addWidget(w)
        win.body.addLayout(op)
        answers.body.addWidget(self.show_answer)

        # privacy and the rest of the behaviour
        priv = Card("Приватность и работа в фоне", icon_name="eye_off")
        for w in (self.hide_cap, self.plain_cursor, self.to_tray, self.save_tr):
            priv.body.addWidget(w)

        # telegram
        self.tg_card = TelegramCard(s.tg_token, s.tg_auto_send, s.tg_quiet, s.tg_fresh)

        # hotkeys
        keys = Card("Горячие клавиши", "Работают во всех программах, даже когда окно свёрнуто.", icon_name="sliders")
        f3 = _form()
        self.keys: dict[str, QKeySequenceEdit] = {}
        for name, title in HOTKEY_TITLES.items():
            e = QKeySequenceEdit(QKeySequence(s.hotkeys.get(name, "")))
            e.setMaximumSequenceLength(1)
            e.setClearButtonEnabled(True)
            f3.addRow(_label(title), e)
            self.keys[name] = e
        keys.body.addLayout(f3)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(16, 6, 16, 16)
        lay.setSpacing(12)
        # from what matters most to what is set once and forgotten
        for w in (audio, claude, answers, mats, rec, win, priv, self.tg_card, keys):
            lay.addWidget(w)
        lay.addStretch(1)
        self.setWidget(content)
        self.check_claude()

    def _on_opacity(self, v: int) -> None:
        self.opacity_value.setText(f"{v}%")
        self.opacity_preview.emit(v / 100)

    def _update_auto_hint(self) -> None:
        self.auto_hint.setText({
            "them": "Только вопросы из звука компьютера: преподаватель или собеседник в созвоне.",
            "all": "Вопросы из звука компьютера и с микрофона.",
            "me": "Только ваши вопросы с микрофона, например когда преподаватель рядом и слышен через него.",
        }[self.auto_source.value() or "them"])

    def _update_mode_hint(self) -> None:
        docked = self.win_mode.value() == "docked"
        self.mode_hint.setText("Без заголовка, всегда на одном месте экрана. Свернуть — кнопка «—» в шапке."
                               if docked else "Обычное окно: можно перетаскивать за заголовок.")
        self.dock_pos.setEnabled(docked)
        self.bubble.setEnabled(docked)
        label = self._win_form.labelForField(self.dock_pos)
        if label is not None:
            label.setEnabled(docked)

    def _update_whisper_hint(self) -> None:
        m = self.whisper.value()
        self.whisper_hint.setText(WHISPER_HINTS.get(m, ""))
        self.whisper_hint.setObjectName("faint")
        self.whisper_hint.style().unpolish(self.whisper_hint)
        self.whisper_hint.style().polish(self.whisper_hint)

    def _update_provider(self) -> None:
        p = self.provider.value() or "claude"
        self.provider_hint.setText(PROVIDER_HINTS[p])
        self.claude_box.setVisible(p == "claude")
        self.gemini_box.setVisible(p == "gemini")
        self.chatgpt_box.setVisible(p == "chatgpt")
        self.gemini_model.setEnabled(bool(self.gemini_key.text().strip()))
        if hasattr(self, "formula_claude"):
            self.formula_claude.setVisible(p == "claude")
            self.formula_gemini.setVisible(p == "gemini")
            self.formula_chatgpt.setVisible(p == "chatgpt")
            self._update_formula_hint()
        if p == "chatgpt" and self.chatgpt_state == "unknown":
            self.check_chatgpt()

    # ---------- ChatGPT (Codex) ----------
    def _fill_cx_models(self, combo: QComboBox, current: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        items = [tuple(m) for m in self._cx_models]
        if current and current not in [m for m, _ in items]:
            items.insert(0, (current, current))
        for mid, name in items:
            combo.addItem(_model_title(mid, name), mid)
            combo.setItemData(combo.count() - 1, mid, Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        _fit_popup(combo)
        combo.blockSignals(False)

    def check_chatgpt(self) -> None:
        self.chatgpt_state = "checking"
        self.cx_check.setEnabled(False)
        self.cx_dot.set_color(theme.FAINT)
        self.cx_label.setText("Проверяю Codex и вход в ChatGPT…")
        threading.Thread(target=lambda: self._cx_status.emit(chatgpt_api.probe()), daemon=True).start()

    def _apply_cx_status(self, r: dict) -> None:
        state = r.get("state", "error")
        self.chatgpt_state = state
        self.cx_check.setEnabled(True)
        self.cx_dot.set_color(theme.OK if state == "ready" else theme.ERROR)
        self.cx_label.setText(f"ChatGPT: {r.get('text', '')}" if state == "ready" else r.get("text", ""))
        self.cx_login.setVisible(state == "unauthorized")
        models = r.get("models") or []
        if models:
            self._cx_models = [list(m) for m in models]
            ids = [m for m, _ in models]
            cur = self.chatgpt_model.currentData() or ""
            if cur not in ids:  # the saved model is gone: the lecture default, else the account's default
                cur = next((m for m in ids if "terra" in m), r.get("default") or ids[0])
            self._fill_cx_models(self.chatgpt_model, cur)
            fcur = self.formula_chatgpt.currentData() or ""
            if fcur not in ids:
                fcur = next((m for m in ids if "luna" in m), ids[-1])
            self._fill_cx_models(self.formula_chatgpt, fcur)
            self.chatgpt_hint.setText(chatgpt_hint(cur))
        self.chatgpt_checked.emit(r)

    def _chatgpt_login(self) -> None:
        err = chatgpt_api.start_login()
        if err:
            self.cx_label.setText(err)
        else:
            self.cx_label.setText("Войдите в аккаунт ChatGPT в открывшемся браузере, затем нажмите «Проверить».")

    # ---------- Gemini Live ----------
    def check_live(self) -> None:
        from recapybara.audio import gemini_live
        key = self.gemini_key.text().strip() or next((k for _n, k in self._keys if k.strip()), "")
        if not key:
            self._apply_live_status(False, "Нужен ключ Gemini: добавьте его в карточке «Ассистент» → Gemini API "
                                           "(бесплатно на aistudio.google.com/apikey)")
            return
        self.live_check.setEnabled(False)
        self.live_dot.set_color(theme.FAINT)
        self.live_label.setText("Проверяю Gemini Live…")
        langs = self.langs.values()
        threading.Thread(target=lambda: self._live_status.emit(*gemini_live.check(key, langs)), daemon=True).start()

    def _apply_live_status(self, ok: bool, text: str) -> None:
        self.live_check.setEnabled(True)
        self.live_dot.set_color(theme.OK if ok else theme.ERROR)
        self.live_label.setText(text)

    # ---------- Gemini plan and limits ----------
    def set_detected_tier(self, tier: str, stale: list | None = None) -> None:
        """free | paid, as the last Gemini limit error revealed it (shown under «План» in «Авто»); stale = models
        whose real limit differs from the built-in free table."""
        changed = tier != self._detected_tier
        self._detected_tier = tier
        self._stale = list(stale or [])
        self._update_tier_hint()
        if changed:
            self._refill_models()
        else:
            self._update_model_hint()

    def _free_mode(self) -> bool:
        t = self.gemini_tier.value() or "auto"
        return t == "free" or (t == "auto" and self._detected_tier != "paid")

    def _on_tier_changed(self) -> None:
        self._update_tier_hint()
        self._refill_models()

    def _refill_models(self) -> None:
        self._fill_gemini_models(self._gemini_models, self.gemini_model.currentData() or "")
        if hasattr(self, "formula_gemini"):
            self._fill_formula_models(self.formula_gemini.currentData() or "")

    def _visible_models(self, models: list, keep: str) -> list:
        """On the free plan only models with a free limit; the chosen one stays so the setting is not lost."""
        models = [list(m) for m in models]
        if not self._free_mode():
            return models
        ok, _zero, _unknown = usage_mod.split_free(models)
        return ok + [m for m in models if m[0] == keep and m not in ok]

    def _update_model_hint(self) -> None:
        if not hasattr(self, "gemini_model_hint"):
            return
        link = ('<a href="https://aistudio.google.com/rate-limit" style="color:#9aa4ff">AI Studio</a>')
        cur = self.gemini_model.currentData() or ""
        if not self._free_mode():
            self.gemini_model_hint.setText("")
            self.gemini_model_hint.hide()
            return
        self.gemini_model_hint.show()
        status = usage_mod.free_status(cur) if cur else "ok"
        if self._stale:
            names = ", ".join(self._stale[:3])
            text = (f"<span style='color:{theme.WARN}'>Лимиты в программе устарели</span> ({names}: Google ответил "
                    f"другими цифрами) — лучше обновить данные по таблице в {link}.")
        elif status == "zero":
            text = (f"<span style='color:{theme.WARN}'>У этой модели нет бесплатного лимита</span> — выберите другую. "
                    f"Если в {link} она стала бесплатной, данные в программе пора обновить.")
        elif status == "unknown":
            text = (f"Для этой модели в программе нет данных о бесплатном лимите — если она не отвечает, лучше "
                    f"обновить данные по таблице в {link}.")
        else:
            row = usage_mod.GEMINI_FREE_LIMITS.get(usage_mod.free_key(
                usage_mod.GEMINI_ALIAS_GUESS.get(cur, cur)), {})
            lim = (f"{row['minute']} в минуту, {row['day']} в день · " if row.get("minute") else "")
            text = (f"{lim}Показаны только модели с бесплатным лимитом (данные {link} от "
                    f"{usage_mod.GEMINI_LIMITS_DATE}).")
        self.gemini_model_hint.setText(text)

    def _update_tier_hint(self) -> None:
        t = self.gemini_tier.value() or "auto"
        if t == "auto":
            found = {"paid": "платный (Tier 1 или выше)"}.get(self._detected_tier, "бесплатный")
            text = (f"Сейчас: {found}. Google не сообщает план напрямую — программа узнаёт его из ответов. "
                    '<a href="https://aistudio.google.com/projects" style="color:#9aa4ff">Мой план в AI Studio</a>')
        else:
            text = GEMINI_TIER_INFO[t]
        self.gemini_tier_hint.setText(text)
        self.gemini_tier_hint.setToolTip("Подписка Google AI Pro/Ultra в приложении Gemini на лимиты ключа не влияет: "
                                         "они привязаны к проекту в Google Cloud и его оплате.")

    # ---------- model for «Умные формулы» ----------
    def _fill_formula_models(self, current: str) -> None:
        self.formula_gemini.blockSignals(True)
        self.formula_gemini.clear()
        models = self._visible_models(self._gemini_models, current)
        names = {m: n for m, n in self._gemini_models}
        lite = gemini_api.pick_lite([m for m, _ in models] or [m for m, _ in self._gemini_models],
                                    self.gemini_model.currentData() or "")
        self.formula_gemini.addItem(f"Авто ({_model_title(lite, names.get(lite, '')).removeprefix('Gemini ')})", "")
        self.formula_gemini.setItemData(0, lite, Qt.ItemDataRole.ToolTipRole)
        for mid, name in models:
            self.formula_gemini.addItem(_model_title(mid, name), mid)
            self.formula_gemini.setItemData(self.formula_gemini.count() - 1, mid, Qt.ItemDataRole.ToolTipRole)
        if current and self.formula_gemini.findData(current) < 0:
            self.formula_gemini.addItem(current, current)
        self.formula_gemini.setCurrentIndex(max(0, self.formula_gemini.findData(current)))
        _fit_popup(self.formula_gemini)
        self.formula_gemini.blockSignals(False)

    def _update_formula_hint(self) -> None:
        if (self.provider.value() or "claude") == "chatgpt":
            mid = self.formula_chatgpt.currentData() or ""
            text = ("Luna быстрее всех и почти не тратит лимит подписки: лучший выбор для формул."
                    if "luna" in mid else "Формулы идут частыми мелкими запросами: модель сильнее Luna быстрее "
                                          "расходует лимит подписки.")
        elif (self.provider.value() or "claude") == "gemini":
            mid = self.formula_gemini.currentData() or ""
            text = ("Формулы идут частыми мелкими запросами: лёгкая Flash-Lite тратит меньше всего лимита."
                    if not mid else "Каждый пакет формул — отдельный запрос к этой модели: следите за её лимитом.")
        else:
            text = {"haiku": "Haiku — быстрее всех и почти не тратит лимит подписки, но чаще ошибается в формулах.",
                    "sonnet": "Sonnet — хороший баланс точности и расхода лимита (по умолчанию).",
                    "opus": "Opus — точнее всех, но заметно быстрее расходует лимит подписки."}[
                self.formula_claude.value() or "sonnet"]
        self.formula_hint.setText(text)

    def _show_formula_box(self, on: bool, animate: bool) -> None:
        box, anim = self.formula_box, self._formula_anim
        anim.stop()
        self._formula_open = on
        if not animate or not self.isVisible():
            box.setMaximumHeight(16777215 if on else 0)
            box.setVisible(on)
            return
        if not getattr(self, "_formula_hooked", False):
            anim.finished.connect(self._formula_anim_done)
            self._formula_hooked = True
        if on:
            box.setMaximumHeight(0)
            box.show()
            anim.setStartValue(0)
            anim.setEndValue(box.sizeHint().height())
        else:
            anim.setStartValue(box.height())
            anim.setEndValue(0)
        anim.start()

    def _formula_anim_done(self) -> None:
        if self._formula_open:
            self.formula_box.setMaximumHeight(16777215)
        else:
            self.formula_box.hide()

    # ---------- several Gemini keys ----------
    def _fill_keys(self) -> None:
        self.key_pick.blockSignals(True)
        self.key_pick.clear()
        for i, (name, key) in enumerate(self._keys):
            tail = f" · …{key.strip()[-4:]}" if len(key.strip()) > 8 else (" · без ключа" if not key.strip() else "")
            self.key_pick.addItem(f"{name or f'Ключ {i + 1}'}{tail}")
        self.key_pick.setCurrentIndex(self._key_i)
        self.key_pick.blockSignals(False)
        _fit_popup(self.key_pick)
        name, key = self._keys[self._key_i]
        self.key_name.setText(name)
        if self.gemini_key.text() != key:
            self.gemini_key.setText(key)
        self.key_del.setEnabled(len(self._keys) > 1 or bool(key))
        self.gemini_auto_key.setVisible(len(self._keys) > 1)

    def _on_key_pick(self, i: int) -> None:
        if 0 <= i < len(self._keys) and i != self._key_i:
            self._key_i = i
            self.gemini_dot.set_color(theme.FAINT)
            self.gemini_dot.setToolTip("")
            self._fill_keys()
            self._update_provider()

    def _on_key_name(self, text: str) -> None:
        self._keys[self._key_i][0] = text.strip()
        self._fill_keys()

    def _on_key_text(self, text: str) -> None:
        self._keys[self._key_i][1] = text.strip()
        self._fill_keys()

    def _add_key(self) -> None:
        names = {n for n, _ in self._keys}
        n = len(self._keys) + 1
        while f"Ключ {n}" in names:
            n += 1
        self._keys.append([f"Ключ {n}", ""])
        self._key_i = len(self._keys) - 1
        self._fill_keys()
        self.gemini_dot.set_color(theme.FAINT)
        self.gemini_key.setFocus()

    def _del_key(self) -> None:
        if len(self._keys) <= 1:
            self._keys = [["Основной", ""]]
            self._key_i = 0
        else:
            del self._keys[self._key_i]
            self._key_i = min(self._key_i, len(self._keys) - 1)
        self._fill_keys()
        self._update_provider()

    def _keys_to(self, s: Settings) -> None:
        kept, active = [], 0
        for i, (name, key) in enumerate(self._keys):
            if key.strip():
                if i == self._key_i:
                    active = len(kept)
                kept.append([name.strip() or f"Ключ {len(kept) + 1}", key.strip()])
        s.gemini_keys = kept
        s.gemini_key_active = active
        s.gemini_auto_key = self.gemini_auto_key.isChecked()
        s.gemini_api_key = kept[active][1] if kept else ""
        s.sync_gemini_key()

    def _fill_gemini_models(self, models: list, current: str) -> None:
        self.gemini_model.blockSignals(True)
        self.gemini_model.clear()
        items = [tuple(m) for m in self._visible_models(models, current)] or [(current, current)]
        if current and current not in [m for m, _ in items]:
            items.insert(0, (current, current))
        for mid, name in items:
            title = _model_title(mid, name)
            if self._free_mode() and usage_mod.free_status(mid) == "zero":
                title += " — нет бесплатного лимита"
            self.gemini_model.addItem(title, mid)
            self.gemini_model.setItemData(self.gemini_model.count() - 1, mid, Qt.ItemDataRole.ToolTipRole)
        self.gemini_model.setCurrentIndex(max(0, self.gemini_model.findData(current)))
        self.gemini_model.setToolTip(self.gemini_model.currentData() or "")
        _fit_popup(self.gemini_model)
        self.gemini_model.blockSignals(False)
        self._update_model_hint()

    def check_gemini(self) -> None:
        key = self.gemini_key.text().strip()
        self.gemini_check.setEnabled(False)
        self.gemini_dot.set_color(theme.FAINT)
        self.gemini_info.setText("Проверяю ключ… " + GEMINI_HINT)

        def work():
            ok, text, models = gemini_api.check_key(key)
            self._gemini_status.emit(ok, text, [list(m) for m in models])

        threading.Thread(target=work, daemon=True).start()

    def _apply_gemini_status(self, ok: bool, text: str, models: list) -> None:
        self.gemini_check.setEnabled(True)
        self.gemini_dot.set_color(theme.OK if ok else theme.ERROR)
        self.gemini_dot.setToolTip(text)
        self.gemini_info.setText(f"{text}. {GEMINI_HINT}")
        if models:
            self._gemini_models = models
            current = self.gemini_model.currentData() or ""
            ids = [m for m, _ in models]
            if current not in ids:  # the saved model is gone (Google retires models): take the newest flash
                current = next((m for m in ids if "flash" in m and "lite" not in m), ids[0])
            self._fill_gemini_models(models, current)
            self._fill_formula_models(self.formula_gemini.currentData() or "")
        self._update_provider()

    def _update_stt_mode(self) -> None:
        chain = self.stt_order.chain()
        self.stt_mode_hint.setText(chain_hint(chain))
        for w in (self.live_row, self._live_label_title, self.live_chunk, self._live_chunk_title,
                  self.live_chunk_hint):
            w.setVisible("gemini" in chain)
        self._update_live_chunk()
        self._update_engine_status()
        cloud = "groq" in chain
        r = self.groq_ring
        for w in (self.groq_key, self.groq_check, self.groq_model, self.groq_chunk, self.groq_info, r.combo,
                  r.add_btn, r.name, r.auto):
            w.setEnabled(cloud)
        if cloud:
            r.del_btn.setEnabled(len(r.keys) > 1 or bool(self.groq_key.text().strip()))
        else:
            r.del_btn.setEnabled(False)
        # the row titles go grey too, so it is obvious these fields do nothing in «Только ПК»
        for field in (self._groq_key_row, self.groq_model, self.groq_chunk, r.pick_row, r.name):
            label = self._rec_form.labelForField(field)
            if label is not None:
                label.setEnabled(cloud)

    def _update_live_chunk(self) -> None:
        self.live_chunk_hint.setText(LIVE_CHUNK_HINTS[self.live_chunk.value() or "balanced"])

    def _update_engine_status(self) -> None:
        """«нет ключа» on the cards of the order whose key is missing."""
        order = self.stt_order
        chain = order.chain()
        has_groq = bool(self.groq_key.text().strip()) or any(k for _n, k in self.groq_ring.keys)
        has_gemini = bool(self.gemini_key.text().strip())
        order.set_status("groq", "" if has_groq else "нет ключа", theme.WARN if "groq" in chain else theme.FAINT)
        order.set_status("gemini", "" if has_gemini else "нет ключа",
                         theme.WARN if "gemini" in chain else theme.FAINT)
        order.set_sub("local", f"Whisper {WHISPER_MODELS.get(self.whisper.value(), '')} на компьютере · без интернета")

    def check_groq(self) -> None:
        key = self.groq_key.text().strip()
        if not key:
            self._apply_groq_status(False, "Вставьте ключ Groq")
            return
        self.groq_check.setEnabled(False)
        self.groq_dot.set_color(theme.FAINT)
        model = self.groq_model.value() or "whisper-large-v3"

        def work():
            try:
                self._groq_status.emit(True, GroqClient(key, model).check().capitalize())
            except GroqError as e:
                self._groq_status.emit(False, str(e))

        threading.Thread(target=work, daemon=True).start()

    def _apply_groq_status(self, ok: bool, text: str) -> None:
        self.groq_check.setEnabled("groq" in self.stt_order.chain())
        self.groq_dot.set_color(theme.OK if ok and "недоступна" not in text else theme.ERROR)
        self.groq_dot.setToolTip(text)
        self.groq_info.setText(f"{text}. {GROQ_HINT}" if text else GROQ_HINT)

    def set_session_mode(self, in_session: bool) -> None:
        self.whisper.setToolTip("Новая модель загрузится в фоне, до этого работает прежняя или Groq"
                                if in_session else "")

    def check_claude(self) -> None:
        self.check_btn.setEnabled(False)
        self.status_dot.set_color(theme.FAINT)
        self.status_label.setText("Проверяю Claude Code…")
        threading.Thread(target=lambda: self._status.emit(*claude_cli.check_status()), daemon=True).start()

    def _apply_status(self, state: str, text: str) -> None:
        self.claude_state = state
        self.check_btn.setEnabled(True)
        self.status_dot.set_color(theme.OK if state == "ready" else theme.ERROR)
        self.status_label.setText(f"Claude Code: {text}" if state == "ready" else text)

    def apply_to(self, s: Settings) -> None:
        for k, v in self.devices.values().items():
            setattr(s, k, v)
        s.materials_dir = str(self.materials.folder)
        s.materials_selected = self.materials.selected()
        s.materials_recent = self.materials.recent()
        s.lectures_selected = self.materials.lectures.selected()
        s.tg_auto_send = self.tg_card.auto.switch.isChecked()
        s.tg_quiet = self.tg_card.quiet.switch.isChecked()
        s.tg_fresh = self.tg_card.fresh.switch.isChecked()
        s.claude_model = self.claude_model.value() or s.claude_model
        s.claude_hidden = [m for m in self._claude_hidden if m != s.claude_model]
        s.llm_provider = self.provider.value() or s.llm_provider
        self._keys[self._key_i][1] = self.gemini_key.text().strip()
        self._keys_to(s)
        s.gemini_model = self.gemini_model.currentData() or s.gemini_model
        s.gemini_models = [list(m) for m in self._gemini_models]
        s.gemini_tier = self.gemini_tier.value() or "auto"
        s.formula_model_claude = self.formula_claude.value() or s.formula_model_claude
        s.formula_model_gemini = self.formula_gemini.currentData() or ""
        s.chatgpt_model = self.chatgpt_model.currentData() or s.chatgpt_model
        s.formula_model_chatgpt = self.formula_chatgpt.currentData() or s.formula_model_chatgpt
        s.chatgpt_models = [list(m) for m in self._cx_models]
        s.hide_taskbar = self.hide_taskbar.isChecked()
        s.plain_cursor = self.plain_cursor.isChecked()
        s.claude_effort = self.effort.value() or s.claude_effort
        s.answer_language = self.answer_lang.currentData()
        s.context = self.context.toPlainText()
        s.whisper_model = self.whisper.value() or s.whisper_model
        s.stt_order, s.stt_off = self.stt_order.order(), self.stt_order.off()
        s.live_chunk = self.live_chunk.value() or s.live_chunk
        s.groq_keys, s.groq_key_active, s.groq_auto_key = self.groq_ring.result()
        s.groq_api_key = s.groq_keys[s.groq_key_active][1] if s.groq_keys else ""
        s.sync_groq_key()
        s.groq_model = self.groq_model.value() or s.groq_model
        s.groq_chunk = self.groq_chunk.value() or s.groq_chunk
        s.languages = self.langs.values() or s.languages
        s.math_speech = self.math_speech.isChecked()
        s.answer_graphics = self.answer_graphics.isChecked()
        s.auto_answer = self.auto_answer.isChecked()
        s.answer_justify = self.justify.isChecked()
        s.shot_open = self.shot_open.isChecked()
        s.auto_answer_source = self.auto_source.value() or "them"
        s.math_formulas = self.math_formulas.isChecked()
        s.stt_terms = self.terms.text().strip()
        s.always_on_top = self.on_top.isChecked()
        s.hide_from_capture = self.hide_cap.isChecked()
        s.show_on_answer = self.show_answer.isChecked()
        s.close_to_tray = self.to_tray.isChecked()
        s.save_transcript = self.save_tr.isChecked()
        s.opacity = self.opacity.value() / 100
        s.window_mode = self.win_mode.value() or s.window_mode
        s.dock_position = self.dock_pos.currentData()
        s.show_bubble = self.bubble.isChecked()
        s.hotkeys = {n: e.keySequence().toString(QKeySequence.SequenceFormat.PortableText) for n, e in self.keys.items()}

    def load_from(self, s: Settings) -> None:
        """Puts the saved settings back into the widgets: used when the settings are closed without saving."""
        self.devices.load({"loopback_enabled": s.loopback_enabled, "loopback_device": s.loopback_device,
                           "mic_enabled": s.mic_enabled, "mic_device": s.mic_device})
        mp = self.materials
        if Path(s.materials_dir) != mp.folder:
            mp.set_folder(s.materials_dir)
        mp._selected = set(s.materials_selected)
        mp.lectures.set_folder(s.transcript_dir)
        self.tg_card.auto.switch.setChecked(s.tg_auto_send)
        self.tg_card.quiet.switch.setChecked(s.tg_quiet)
        self.tg_card.fresh.switch.setChecked(s.tg_fresh)
        self.tg_card.token.setText(s.tg_token)
        mp.lectures.set_selected(s.lectures_selected)
        mp.refresh()
        self.claude_model.set_value(s.claude_model)
        self._claude_hidden = list(s.claude_hidden)
        self.claude_model.set_hidden(s.claude_hidden)
        self.provider.set_value(s.llm_provider)
        self._keys = [list(k) for k in s.gemini_keys] or [["Основной", s.gemini_api_key]]
        self._key_i = min(s.gemini_key_active, len(self._keys) - 1)
        self.gemini_key.setText(self._keys[self._key_i][1])
        self.gemini_auto_key.setChecked(s.gemini_auto_key)
        self._fill_keys()
        self._gemini_models = [list(m) for m in s.gemini_models]
        self._fill_gemini_models(s.gemini_models, s.gemini_model)
        self.gemini_tier.set_value(s.gemini_tier)
        self._update_tier_hint()
        self.formula_claude.set_value(s.formula_model_claude)
        self._fill_formula_models(s.formula_model_gemini)
        if s.chatgpt_models:
            self._cx_models = [list(m) for m in s.chatgpt_models]
        self._fill_cx_models(self.chatgpt_model, s.chatgpt_model)
        self._fill_cx_models(self.formula_chatgpt, s.formula_model_chatgpt)
        self.chatgpt_hint.setText(chatgpt_hint(s.chatgpt_model))
        self._update_provider()
        self.hide_taskbar.setChecked(s.hide_taskbar)  # re-emits window_pref with the same value: harmless
        self.plain_cursor.setChecked(s.plain_cursor)
        self.effort.set_value(s.claude_effort)
        self.effort_hint.setText(EFFORT_HINTS[s.claude_effort])
        self.answer_lang.setCurrentIndex(max(0, self.answer_lang.findData(s.answer_language)))
        self.context.setPlainText(s.context)
        self.whisper.set_value(s.whisper_model)
        self._update_whisper_hint()
        self.stt_order.set_state(s.stt_order, s.stt_off)
        self.live_chunk.set_value(s.live_chunk)
        self.groq_key.setText(s.groq_api_key)
        self.groq_ring.load(s.groq_keys, s.groq_key_active, s.groq_auto_key, s.groq_api_key)
        self.groq_model.set_value(s.groq_model)
        self.groq_chunk.set_value(s.groq_chunk)
        self._update_stt_mode()
        self.langs.set_values(s.languages)
        self.math_speech.setChecked(s.math_speech)
        self.answer_graphics.setChecked(s.answer_graphics)
        self.auto_answer.setChecked(s.auto_answer)
        self.justify.setChecked(s.answer_justify)
        self.shot_open.setChecked(s.shot_open)
        self.auto_source.set_value(s.auto_answer_source)
        self.auto_box.setVisible(s.auto_answer)
        self.math_formulas.setChecked(s.math_formulas)
        self.terms.setText(s.stt_terms)
        self.on_top.setChecked(s.always_on_top)
        self.hide_cap.setChecked(s.hide_from_capture)
        self.show_answer.setChecked(s.show_on_answer)
        self.to_tray.setChecked(s.close_to_tray)
        self.save_tr.setChecked(s.save_transcript)
        self.opacity.setValue(round(s.opacity * 100))
        self.win_mode.set_value(s.window_mode)
        self.dock_pos.setCurrentIndex(max(0, self.dock_pos.findData(s.dock_position)))
        self.bubble.setChecked(s.show_bubble)
        self._update_mode_hint()
        for name, e in self.keys.items():
            e.setKeySequence(QKeySequence(s.hotkeys.get(name, "")))

    def validate(self) -> str:
        if not self.langs.values():
            return "Отметьте хотя бы один язык речи."
        v = self.devices.values()
        if not (v["loopback_enabled"] or v["mic_enabled"]):
            return "Включите хотя бы один источник звука."
        return ""
