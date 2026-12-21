"""Settings card «Telegram»: the bot token, linking the phone and whether every answer goes there.
Its height never changes: buttons are disabled, not hidden."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from recapybara.ui import icons, theme
from recapybara.ui.controls import Card, HintLabel, StatusDot, SwitchRow, tool_button

BOTFATHER_HINT = ('Создайте своего бота: в Telegram откройте <a href="https://t.me/BotFather" style="color:#9aa4ff">'
                  '@BotFather</a>, отправьте /newbot, придумайте имя и вставьте сюда токен, который он пришлёт. '
                  'Бот работает, пока открыт Recapybara.')


class TelegramCard(Card):
    connect_bot = Signal(str)  # token
    open_bot = Signal()
    unlink = Signal()
    new_code = Signal()

    def __init__(self, token: str, auto_send: bool, quiet: bool = False, fresh: bool = False, parent=None):
        super().__init__("Telegram", "Ответы приходят в ваш Telegram — с формулами красивыми картинками, — а из бота "
                         "можно управлять программой: спросить по речи или экрану, написать вопрос, поставить паузу.",
                         icon_name="send", parent=parent)
        self.token = QLineEdit(token)
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("123456789:AA…  токен от @BotFather")
        self.token.setToolTip("Токен хранится в settings.json рядом с программой")
        self.token.returnPressed.connect(self._connect)
        self.dot = StatusDot(theme.FAINT)
        self.connect_btn = QPushButton("Подключить")
        self.connect_btn.clicked.connect(self._connect)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.token, 1)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.connect_btn)
        self.body.addLayout(row)
        hint = HintLabel(BOTFATHER_HINT)
        hint.setOpenExternalLinks(True)
        self.body.addWidget(hint)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.RichText)
        self.status.setMinimumHeight(38)
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.open_btn = QPushButton("Открыть бота")
        self.open_btn.setIcon(icons.icon("send", theme.ACCENT_HOVER, 15))
        self.open_btn.clicked.connect(self.open_bot)
        self.unlink_btn = QPushButton("Отвязать")
        self.unlink_btn.setToolTip("Бот перестанет присылать ответы и слушаться этот аккаунт")
        self.unlink_btn.clicked.connect(self.unlink)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(self.status, 1)
        srow.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        srow.addWidget(self.unlink_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(srow)

        # the pairing code: typed into the bot instead of opening the link (handy from the phone)
        self.code_box = QFrame()
        self.code_box.setObjectName("tgCode")
        self.code_box.setStyleSheet(f"QFrame#tgCode {{ background: {theme.BG}; border: 1px solid {theme.BORDER}; "
                                    "border-radius: 10px; }")
        cb = QHBoxLayout(self.code_box)
        cb.setContentsMargins(12, 8, 8, 8)
        cb.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.code_title = QLabel("Код сопряжения")
        self.code_title.setObjectName("muted")
        self.code_hint = QLabel("Отправьте его боту — и он привяжется")
        self.code_hint.setObjectName("faint")
        col.addWidget(self.code_title)
        col.addWidget(self.code_hint)
        self.code = QLabel("—")
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setStyleSheet(f"font: 600 17pt 'Cascadia Mono', Consolas, monospace; color: {theme.ACCENT_HOVER}; "
                                "letter-spacing: 3px; background: transparent; border: none;")
        self.copy_btn = tool_button("copy", "Скопировать код", size=16)
        self.copy_btn.clicked.connect(self._copy_code)
        self.renew_btn = tool_button("refresh", "Новый код (старый перестанет работать)", size=16)
        self.renew_btn.clicked.connect(self.new_code)
        cb.addLayout(col, 1)
        cb.addWidget(self.code)
        cb.addWidget(self.copy_btn)
        cb.addWidget(self.renew_btn)
        self.body.addWidget(self.code_box)
        self._code = ""
        self.auto = SwitchRow("Присылать каждый ответ", auto_send,
                              "Иначе в Telegram приходят только ответы на вопросы из бота и те, что вы отправите "
                              "кнопкой ✈ над ответом.")
        self.body.addWidget(self.auto)
        self.quiet = SwitchRow("Не открывать окно на ПК", False,
                               "Вопрос из Telegram не разворачивает окно на компьютере: ответ тихо появится "
                               "в программе и придёт в бот.")
        self.fresh = SwitchRow("Вопрос из Telegram — с чистого листа", False,
                               "Перед каждым вопросом из бота ассистент забывает прошлые ответы (на экране они "
                               "остаются). Материалы, транскрипт и скрины он помнит.")
        self.body.addWidget(self.quiet)
        self.body.addWidget(self.fresh)
        self.quiet.switch.setChecked(quiet)
        self.fresh.switch.setChecked(fresh)
        self.set_state("off", "", "", "")

    def _copy_code(self) -> None:
        if self._code:
            from PySide6.QtGui import QGuiApplication
            QGuiApplication.clipboard().setText(self._code)
            self.code_hint.setText("Скопировано — вставьте в чат с ботом")

    def _connect(self) -> None:
        self.connect_bot.emit(self.token.text().strip())

    def set_state(self, kind: str, text: str, username: str, linked: str, code: str = "") -> None:
        bot = f"<b>@{username}</b>" if username else "Бот"
        if kind == "off":
            color, msg = theme.FAINT, "Бот не подключён."
        elif kind == "connecting":
            color, msg = theme.WARN, "Подключаюсь к Telegram…"
        elif kind == "error":
            color, msg = theme.ERROR, text or "Нет связи с Telegram"
        elif linked:
            color, msg = theme.OK, f"{bot} привязан: {linked}. Ответы и кнопки — в чате с ботом."
        else:
            color = theme.WARN
            msg = (f"{bot} работает. Нажмите «Открыть бота» → <b>Запустить</b> или отправьте боту код "
                   "сопряжения — так он запомнит ваш аккаунт.")
        self.dot.set_color(color)
        self.status.setText(f'<span style="color:{theme.MUTED if kind != "error" else theme.ERROR}">{msg}</span>')
        self.open_btn.setEnabled(kind == "ok" and bool(username))
        self.open_btn.setText("Открыть чат" if linked else "Открыть бота")
        self.unlink_btn.setEnabled(bool(linked))
        pairing = kind == "ok" and not linked and bool(code)
        self._code = code if pairing else ""
        self.code.setText(f"{code[:3]} {code[3:]}" if pairing else "— — —")
        self.code.setEnabled(pairing)
        self.copy_btn.setEnabled(pairing)
        self.renew_btn.setEnabled(pairing)
        if linked:
            self.code_hint.setText("Не нужен: аккаунт уже привязан")
        elif pairing:
            self.code_hint.setText(f"Отправьте его боту {('@' + username) if username else ''} — и он привяжется")
        else:
            self.code_hint.setText("Появится, когда бот подключится")
        self.connect_btn.setText("Переподключить" if kind in ("ok", "error") else "Подключить")
