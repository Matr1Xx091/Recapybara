import base64
import io
import threading
import time
from datetime import datetime

from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton,
                               QSizeGrip, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from recapybara.claude import cli as claude_cli
from recapybara.claude import chatgpt as chatgpt_api
from recapybara.claude.chatgpt import ChatGPTSession
from recapybara.core import materials
from recapybara.core import questions
from recapybara.core import screenshot
from recapybara.audio.capture import LOOPBACK, MIC
from recapybara.claude.gemini import GeminiSession, key_id, pick_lite
from recapybara.claude.session import BUSY, ERROR, OFF, READY, STARTING, WARMING, ClaudeSession
from recapybara.core.hotkeys import GlobalHotkeys
from recapybara.core.paths import resource
from recapybara.core.session import Session
from recapybara.core.settings import CLAUDE_MODELS, GROQ_MODELS, Settings
from recapybara.claude import model_test
from recapybara.ui import icons, theme, winstyle
from recapybara.core.usage import GeminiUsage, GroqUsage, UsageStats
from recapybara.ui import exporter
from recapybara.ui.bubble import ReturnBubble
from recapybara.ui.export_dialog import ExportDialog, ForgetDialog
from recapybara.ui.model_test import ModelTestCard
from recapybara.ui.overlay import Overlay, confirm_card
from recapybara.ui.stt_view import AiPopup, SttChip, SttPopup, chip_color
from recapybara.ui.cursor_guard import CursorGuard
from recapybara.ui.usage_view import UsageChip, UsagePopup
from recapybara.ui.usage_view import stale as usage_stale
from recapybara.ui.controls import LevelBar, StatusDot, tool_button
from recapybara.ui.notify import LogoBell, NotifyPopup, Toast
from recapybara.ui.session_page import SessionPage
from recapybara.ui.settings_page import SettingsPage

APP_TITLE = "Recapybara 2.3"
MODE_TITLES = {"speech": "По речи", "screen": "По экрану", "both": "Речь + экран", "note": "Вопрос"}
AI_NAMES = {"claude": "Claude", "gemini": "Gemini", "chatgpt": "ChatGPT"}
CLAUDE_STATES = {  # {ai} = Claude | Gemini | ChatGPT
    OFF: ("{ai} выключен", theme.FAINT), STARTING: ("{ai} запускается", theme.WARN),
    WARMING: ("{ai} изучает материалы", theme.WARN), READY: ("{ai} готов", theme.OK),
    BUSY: ("{ai} отвечает", theme.ACCENT), ERROR: ("{ai}: ошибка", theme.ERROR),
}
DOCK_GAP = 0  # docked window: pressed right against the screen edge
DOCK_GAP_CENTER = 40  # vertical gap when the window is centred vertically
SETTINGS_MIN_WIDTH = 440
SESSION_MIN_WIDTH = 500  # narrower squeezes the answer buttons and the header
MAX_CONTEXT_SHOTS = 12

RECAP_ENTRIES = 12
RECAP_CHARS = 12_000
SETUP_SIZE = QSize(640, 880)
SESSION_SIZE = QSize(500, 860)


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


class SourceChip(QWidget):
    """«Они» / «Я» with the sound level; a click mutes or unmutes this source."""

    COLORS = {"off": theme.FAINT, "on": theme.OK, "paused": theme.WARN, "error": theme.ERROR, "muted": theme.ERROR}
    clicked = Signal()

    def __init__(self, title: str, color: str, muted_icon: str, what: str, parent=None):
        super().__init__(parent)
        self.color, self.what = color, what
        self.state, self.device = "off", ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dot = StatusDot(theme.FAINT)
        self.name = QLabel(title)
        self.bar = LevelBar(color, height=5)
        self.bar.setFixedWidth(44)
        self.off_icon = QLabel()
        self.off_icon.setPixmap(icons.pixmap(muted_icon, theme.ERROR, 15))
        self.off_icon.setFixedWidth(44)
        self.off_icon.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(5)
        lay.addWidget(self.dot)
        lay.addWidget(self.name)
        lay.addWidget(self.bar)
        lay.addWidget(self.off_icon)
        self._paint()

    def set_state(self, state: str, tip: str = "") -> None:
        self.state = state
        if tip and state != "error":
            self.device = tip
        self.dot.set_color(self.COLORS[state])
        if state != "on":
            self.bar.reset()
        self._paint(tip if state == "error" else "")

    def _paint(self, error: str = "") -> None:
        muted = self.state == "muted"
        self.bar.setVisible(not muted)
        self.off_icon.setVisible(muted)
        self.name.setStyleSheet(f"color: {theme.FAINT if muted else self.color}; font-weight: 600;"
                                + (" text-decoration: line-through;" if muted else ""))
        head = error or self.device or self.what.capitalize()
        action = "включить" if muted else "выключить"
        self.setToolTip(f"{head}\n{'Звук выключен: не слушаю. ' if muted else ''}Нажмите, чтобы {action} {self.what}")

    def mousePressEvent(self, e) -> None:
        # taken here: otherwise the press goes on to the window, which in the floating mode starts dragging it
        # by the header and the click never arrives
        e.accept()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.state != "off" and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class InfoChip(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.dot = StatusDot(theme.FAINT)
        self.label = QLabel()
        self.label.setObjectName("faint")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addWidget(self.dot)
        lay.addWidget(self.label)

    def set(self, text: str, color: str, tip: str = "") -> None:
        self.label.setText(text)
        self.dot.set_color(color)
        self.setToolTip(tip)


class CaptureGuard(QObject):
    """«Невидимо для демонстрации экрана» for every separate window of the program, not only the main one:
    drop-down lists, menus, tooltips, popups, the return bubble."""

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, e) -> bool:
        if e.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            winstyle.exclude_from_capture(obj, self.settings.hide_from_capture)
        return False


class MainWindow(QWidget):
    _shot_ready = Signal(int, str, str)  # request id, base64, error
    _materials_ready = Signal(int, list)
    _ctx_shot_ready = Signal(str, str, str)  # base64, time, error
    _limits_ready = Signal(object)  # rate_limit_info or None
    _verified = Signal(str, bool, str)  # what (groq | claude | gemini), works, details: the check after a restart

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.session: Session | None = None
        # both assistants exist; self.claude is whichever is chosen (Claude Code or Gemini API)
        self.assistants = {"claude": ClaudeSession(self), "gemini": GeminiSession(self),
                           "chatgpt": ChatGPTSession(self)}
        self.hotkeys: GlobalHotkeys | None = None
        self.history: list[dict] = []
        self._cleared_answers: list[dict] = []  # answers removed by «Очистить»: kept only for the PDF export
        self.view_index = -1
        self._active_entry: dict | None = None
        self._ask_started = 0.0
        self._request_id = 0
        self._materials_gen = 0
        self._materials: list[materials.Material] = []
        self._pending_question: list[dict] | None = None
        # «Автоответ»: a question heard in the transcript is answered once the speaker pauses
        self._auto_q = ""
        self._auto_since = 0.0
        self._auto_last = 0.0
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self._auto_fire)
        self._claude_started = False
        self._quitting = False
        self._styled = False
        self._cursor_guard = CursorGuard(self)
        self._capture_guard = CaptureGuard(settings, self)
        # screenshots saved for context without an answer: {b64, time, thumb, dialog}
        self.shots: list[dict] = []
        self._shots_cleared = False
        self._snapping = False
        self._forget_before = 0  # history entries before this index are not recapped to a new dialog
        self._exporter = None
        self._export_folder = ""  # one folder per session for all its exports
        self._session_started = datetime.now()
        for a in self.assistants.values():
            a.prefix_provider = self._context_prefix

        self.setObjectName("root")
        # always our own frame: the system title bar is gone (its close button used to stay lit), so the header
        # has its own minimize/close buttons and drags the window
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowMinimizeButtonHint | Qt.WindowType.WindowSystemMenuHint)
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(QIcon(str(resource("assets", "icon.ico"))))
        self._resize_fit(SETUP_SIZE)
        self._build()
        self._build_tray()

        self._shot_ready.connect(self._on_shot)
        self._ctx_shot_ready.connect(self._on_ctx_shot)
        self._materials_ready.connect(self._on_materials)
        self.usage = UsageStats()
        self._groq_usages: dict[str, GroqUsage] = {}  # per key: each Groq key has its own limits
        self._gemini_usages: dict[str, GeminiUsage] = {}  # per key: each AI Studio project has its own limits
        self.gemini_usage.custom = self.settings.gemini_limits
        self.settings_page.set_detected_tier(self.gemini_usage.detected_tier, self.gemini_usage.stale_limits())
        self._limits_checking = False
        for a in self.assistants.values():
            # events of the assistant that is not chosen right now are ignored
            on = (lambda f, a=a: (lambda *args: f(*args) if a is self.claude else None))
            a.state_changed.connect(on(self._on_claude_state))
            a.delta.connect(on(self._on_delta))
            a.done.connect(on(self._on_done))
            a.failed.connect(on(self._on_failed))
            a.cancelled.connect(on(self._on_cancelled))
            a.context_tokens.connect(on(self._on_context))
            a.usage.connect(on(lambda kind, u: self._on_usage("answers", kind, u)))
            a.limits.connect(on(self._on_limits))
        self.assistants["gemini"].gemini_event.connect(self._on_gemini_event)
        self.assistants["gemini"].key_changed.connect(self._on_key_auto_switched)
        self._apply_gemini_keys()
        self._limits_ready.connect(self._on_probe_done)
        self._verified.connect(self._on_verified)
        self._verifying = ""  # "retry" | "check": the assistant was just restarted from a notification
        self._tick = QTimer(self, interval=500)
        self._tick.timeout.connect(self._update_thinking)
        self._show_setup()
        self._apply_cursor()
        # the user's Telegram bot: answers to the phone, buttons and questions from it
        from recapybara.ui.tg_link import TgLink
        self.tg = TgLink(self)
        card = self.settings_page.tg_card
        card.connect_bot.connect(self.tg.connect_token)
        card.open_bot.connect(self.tg.open_bot)
        card.unlink.connect(self.tg.unlink)
        card.new_code.connect(self.tg.new_code)
        card.auto.toggled.connect(self._on_tg_auto)
        card.quiet.toggled.connect(lambda on: self._set_tg_flag("tg_quiet", on))
        card.fresh.toggled.connect(lambda on: self._set_tg_flag("tg_fresh", on))
        self.page.send_tg.connect(lambda: self.tg.send_entry(
            self.history[self.view_index] if 0 <= self.view_index < len(self.history) else None))
        QTimer.singleShot(1200, self.tg.restart)

    def _on_tg_auto(self, on: bool) -> None:
        self._set_tg_flag("tg_auto_send", on)

    def _set_tg_flag(self, name: str, on: bool) -> None:
        """Telegram switches apply at once (from the settings card or from the bot)."""
        setattr(self.settings, name, on)
        self.settings.save()
        card = self.settings_page.tg_card
        sw = {"tg_auto_send": card.auto, "tg_quiet": card.quiet, "tg_fresh": card.fresh}[name]
        if sw.switch.isChecked() != on:
            sw.switch.blockSignals(True)
            sw.switch.setChecked(on)
            sw.switch.blockSignals(False)

    @property
    def claude(self):
        """The chosen assistant: ClaudeSession, GeminiSession or ChatGPTSession (same interface)."""
        return self.assistants.get(self.settings.llm_provider, self.assistants["claude"])

    def _ai(self) -> str:
        return AI_NAMES.get(self.settings.llm_provider, "Claude")

    def _ai_model(self) -> str:
        s = self.settings
        return {"gemini": s.gemini_model, "chatgpt": s.chatgpt_model}.get(s.llm_provider, s.claude_model)

    # ================= UI =================
    def _build(self) -> None:
        # header
        # the logo doubles as the notifications button in a session (bell chip + counter on it)
        self.logo = LogoBell(QIcon(str(resource("assets", "icon.png"))).pixmap(96, 96))
        self.bell = self.logo
        self.bell.clicked.connect(self._show_notes)
        self.title = QLabel(APP_TITLE)
        self.title.setObjectName("h1")
        self.subtitle = QLabel("Ассистент для лекций и собраний")
        self.subtitle.setObjectName("muted")
        self.src = {LOOPBACK: SourceChip("Они", theme.THEM_COLOR, "speaker-off", "звук компьютера"),
                    MIC: SourceChip("Я", theme.ME_COLOR, "mic-off", "микрофон")}
        for kind, chip in self.src.items():
            chip.clicked.connect(lambda k=kind: self._toggle_mute(k))
        self.pause_btn = tool_button("pause", "Пауза записи")
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.transcript_btn = tool_button("list", "Показать/скрыть транскрипт", checkable=True)
        self.transcript_btn.toggled.connect(self._toggle_transcript)
        self.pin_btn = tool_button("pin", "Поверх всех окон", checkable=True)
        self.pin_btn.toggled.connect(self._toggle_pin)
        self.dock_btn = tool_button("dock", "Закреплённое окно (без заголовка, на одном месте).\n"
                                    "Выключите, чтобы окно стало плавающим", checkable=True)
        self.dock_btn.toggled.connect(self._toggle_dock)
        self.settings_btn = tool_button("sliders", "Настройки (нажмите ещё раз, чтобы выйти без сохранения)",
                                        checkable=True)
        self.settings_btn.clicked.connect(self._toggle_session_settings)
        self.min_btn = tool_button("minus", "Свернуть")
        self.min_btn.clicked.connect(self._minimize)
        self.close_btn = tool_button("x", "Закрыть программу")
        self.close_btn.clicked.connect(self.close)
        self.end_btn = tool_button("power", "Завершить сессию", color=theme.ERROR)
        self.end_btn.setObjectName("danger")
        self.end_btn.clicked.connect(self.end_session)
        # end_btn is always last
        self.session_tools = [self.pause_btn, self.transcript_btn, self.pin_btn, self.dock_btn,
                              self.settings_btn, self.end_btn]

        head = QHBoxLayout()
        head.setContentsMargins(12, 10, 8, 4)
        head.setSpacing(8)
        head.addWidget(self.logo)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        self.titles_w = QWidget()
        self.titles_w.setLayout(titles)
        titles.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.titles_w)
        head.addWidget(self.src[LOOPBACK])
        head.addSpacing(4)
        head.addWidget(self.src[MIC])
        head.addStretch(1)
        head.setSpacing(4)
        for b in self.session_tools[:-1] + [self.min_btn, self.end_btn, self.close_btn]:
            head.addWidget(b)

        self.whisper_chip = SttChip()
        self.whisper_chip.clicked.connect(self._show_stt)
        self.stt_popup = SttPopup(self)
        self.stt_popup.changed.connect(self._on_stt_switch)
        self.stt_popup.pinned.connect(self._on_stt_pin)
        self.stt_popup.key_picked.connect(self._on_groq_key_picked)
        self._stt_text, self._stt_color = "", theme.FAINT
        self.claude_chip = SttChip()
        self.claude_chip.label._min_chars = 15  # the assistant state matters more than the recognition details
        self.claude_chip.clicked.connect(self._show_ai)
        self.ai_popup = AiPopup(self)
        self.ai_popup.changed.connect(self._on_ai_switch)
        self.ai_popup.key_picked.connect(self._on_key_picked)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(2)
        self.busy.hide()
        chips = QHBoxLayout()
        chips.setContentsMargins(18, 0, 16, 4)
        chips.setSpacing(12)
        chips.addWidget(self.whisper_chip)
        chips.addWidget(self.claude_chip)
        chips.addStretch(1)
        self.usage_chip = UsageChip()
        self.usage_chip.clicked.connect(self._show_usage)
        chips.addWidget(self.usage_chip)
        self.notes_popup = NotifyPopup(self)
        self.notes_popup.cleared.connect(self._clear_notes)
        self.notes_popup.mode_changed.connect(self._set_notify_mode)
        self._notes: list[dict] = []
        self.usage_popup = UsagePopup(self)
        self.usage_popup.refresh.connect(lambda: self._probe_limits(force=True))
        self.chips_w = QWidget()
        self.chips_w.setLayout(chips)

        # floats over the bottom of the window: nothing moves
        self.banner = Toast(self, bottom=self._toast_bottom)
        self.banner.posted.connect(self._log_note)
        self.banner.action_used.connect(self._action_used)
        self.notes_popup.action_used.connect(self._action_used)
        self._unread: list[str] = []  # kinds of notifications not seen yet, repeats included
        self._apply_notify_mode()

        # pages
        self.settings_page = SettingsPage(self.settings, before_refresh=self._suspend_capture_for_refresh)
        self.settings_page.opacity_preview.connect(self._preview_opacity)
        self.settings_page.window_pref.connect(self._on_window_pref)
        self.settings_page.test_models.connect(self.run_model_test)
        self.settings_page.chatgpt_checked.connect(self._on_chatgpt_checked)
        self.primary = QPushButton("Начать сессию")
        self.primary.setObjectName("primary")
        self.primary.setIcon(icons.icon("play", "#0c0f22", 16))
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.clicked.connect(self._on_primary)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.clicked.connect(self._cancel_settings)
        footer = QHBoxLayout()
        footer.setContentsMargins(16, 8, 16, 14)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.primary, 1)
        settings_wrap = QWidget()
        sw = QVBoxLayout(settings_wrap)
        sw.setContentsMargins(0, 0, 0, 0)
        sw.setSpacing(0)
        sw.addWidget(self.settings_page, 1)
        sw.addLayout(footer)

        self.page = SessionPage(self.settings.minutes)
        self.page.answer.call("document.body.classList.toggle", "justify", self.settings.answer_justify)
        self.page.ask.connect(self.ask)
        self.page.send_note.connect(lambda: self.ask("note"))
        self.page.stop.connect(self.stop_answer)
        self.page.copy.connect(self.copy_answer)
        self.page.history.connect(self._history_step)
        self.page.copy_transcript.connect(self._copy_transcript)
        self.page.clear_transcript.connect(lambda: self.start_over(False))
        self.page.clear_answers.connect(lambda: self.start_over(True))
        self.page.export_transcript.connect(self.export_transcript)
        self.page.snap.connect(self.snap_context)
        self.page.clear_shots.connect(self.clear_shots)
        self.page.resend_shot.connect(self.resend_shot)
        self.page.open_shot.connect(self.open_shot)
        self.page.shot_open = self.settings.shot_open
        self.page.set_ai(self._ai())
        self.page.export.connect(self.export_answers)
        self.page.minutes.valueChanged.connect(self._on_minutes)

        self.stack = QStackedWidget()
        self.stack.addWidget(settings_wrap)
        self.stack.addWidget(self.page)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addLayout(head)
        root.addWidget(self.chips_w)
        root.addWidget(self.busy)
        root.addWidget(self.stack, 1)

        # docked mode: no title bar, so a corner grip resizes the window; the bubble brings it back when hidden
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.hide()
        self.bubble = ReturnBubble(str(resource("assets", "icon.png")))
        self.bubble.clicked.connect(self._restore_from_bubble)
        self.bubble.moved.connect(self._on_bubble_moved)
        self.bubble.hide_forever.connect(self._bubble_off)
        self.bubble.hide_once.connect(self._bubble_hide_once)
        self._bubble_dismissed = False  # «Убрать значок»: until the window is shown again
        self.bubble.quit_app.connect(self.quit)
        self._reframing = False
        self._placing = False
        self._wide_settings: QSize | None = None  # window size before the settings page widened it
        self._dock_timer = QTimer(self, singleShot=True, interval=200)
        self._dock_timer.timeout.connect(self._on_dock_resized)
        self.overlay = Overlay(self)

    def _resize_fit(self, size: QSize) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        w = min(size.width(), avail.width() - 40)
        h = min(size.height(), avail.height() - 60)
        self.resize(w, h)
        g = self.frameGeometry()
        if not avail.contains(g):
            self.move(max(avail.left(), min(g.left(), avail.right() - g.width())),
                      max(avail.top(), min(g.top(), avail.bottom() - g.height())))

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon(str(resource("assets", "icon.ico"))), self)
        self.tray.setToolTip(APP_TITLE)
        menu = QMenu()
        self.tray_show = QAction(icons.icon("monitor"), "Показать окно", self)
        self.tray_show.triggered.connect(self.toggle_window)
        menu.addAction(self.tray_show)
        menu.addSeparator()
        self.tray_actions = []
        for mode, (text, ic) in {"speech": ("Ответить по речи", "message"), "screen": ("Ответить по экрану", "monitor"),
                                 "both": ("По речи и экрану", "layers")}.items():
            a = QAction(icons.icon(ic, theme.ACCENT), text, self)
            a.triggered.connect(lambda _=False, m=mode: self.ask(m))
            menu.addAction(a)
            self.tray_actions.append(a)
        snap = QAction(icons.icon("camera", theme.ACCENT), "Скрин в контекст", self)
        snap.triggered.connect(self.snap_context)
        menu.addAction(snap)
        self.tray_actions.append(snap)
        self.tray_pause = QAction(icons.icon("pause"), "Пауза", self)
        self.tray_pause.triggered.connect(self.toggle_pause)
        menu.addAction(self.tray_pause)
        self.tray_actions.append(self.tray_pause)
        menu.addSeparator()
        quit_a = QAction(icons.icon("power", theme.ERROR), "Выход", self)
        quit_a.triggered.connect(self.quit)
        menu.addAction(quit_a)
        self.tray.setContextMenu(menu)
        self.tray_menu = menu
        self.tray.activated.connect(self._on_tray)
        self.tray.show()

    # ================= modes =================
    def _show_setup(self) -> None:
        self.stack.setCurrentIndex(0)
        self.setMinimumWidth(self._settings_min_width())
        self.settings_page.set_session_mode(False)
        self.primary.setText("Начать сессию")
        self.primary.setIcon(icons.icon("play", "#0c0f22", 16))
        self.cancel_btn.hide()
        for w in self.session_tools + list(self.src.values()):
            w.hide()
        self.min_btn.show()
        self.close_btn.show()
        self.chips_w.hide()
        self.bell.set_active(False)
        self.notes_popup.hide()
        self.titles_w.show()
        for a in self.tray_actions:
            a.setEnabled(False)

    def _show_session(self) -> None:
        self.setMinimumWidth(SESSION_MIN_WIDTH)
        self.settings_btn.setChecked(False)
        self.stack.setCurrentIndex(1)
        self.titles_w.hide()
        self.bell.set_active(True)
        for w in self.session_tools + list(self.src.values()):
            w.show()
        self.min_btn.show()
        self.close_btn.hide()  # in a session the power button ends it; closing = minimizing
        self.chips_w.show()
        for a in self.tray_actions:
            a.setEnabled(True)

    def _toggle_session_settings(self) -> None:
        """The settings button opens the settings; pressed again it leaves them without saving (like «Отмена»)."""
        if self.session and self.stack.currentIndex() == 0:
            self._cancel_settings()
        else:
            self._show_session_settings()

    def _show_session_settings(self) -> None:
        self.settings_btn.setChecked(True)
        self.settings_page.set_session_mode(True)
        self.primary.setText("Готово")
        self.primary.setIcon(icons.icon("check", "#0c0f22", 16))
        self.cancel_btn.show()
        self._captures_suspended = False
        self.stack.setCurrentIndex(0)
        # the settings fit the session window: its size stays exactly as it was (long rows wrap instead)
        self.setMinimumWidth(SESSION_MIN_WIDTH)

    def _on_primary(self) -> None:
        err = self.settings_page.validate()
        if err:
            self.banner.show_message(err, "warn", 6000)
            return
        if self.session is None:
            self.start_session()
        else:
            self._apply_session_settings()

    def _cancel_settings(self) -> None:
        self.settings_page.devices.stop_tests()
        self.settings_page.load_from(self.settings)  # drop the unsaved edits, or they get saved on exit
        self._preview_opacity(self.settings.opacity)
        if self._captures_suspended and self.session:
            self.session.start_captures()
        self._show_session()
        self._restore_after_settings()

    # ================= session lifecycle =================
    def confirm(self, title: str, text: str, ok_text: str, on_ok, cancel_text: str = "Отмена") -> None:
        """A question inside the window (no separate system dialog)."""
        self.overlay.open(confirm_card(title, text, ok_text, on_ok, self.overlay, cancel_text))

    def start_session(self, confirmed: bool = False) -> None:
        s = self.settings
        self.settings_page.apply_to(s)
        if not confirmed:
            problem = ""
            if s.llm_provider == "claude" and self.settings_page.claude_state in ("missing", "unauthorized"):
                problem = "Claude Code сейчас недоступен"
            elif s.llm_provider == "gemini" and not s.gemini_api_key:
                problem = "Ключ Gemini не указан"
            elif s.llm_provider == "chatgpt" and self.settings_page.chatgpt_state in ("missing", "unauthorized"):
                problem = "ChatGPT (Codex) сейчас недоступен"
            if problem:
                self.confirm("Начать без ассистента?", f"{problem}: ответы работать не будут, транскрипт будет. "
                             "Всё равно начать?", "Начать", lambda: self.start_session(True))
                return
        s.save()
        self.settings_page.devices.stop_tests()
        self.banner.hide()
        self._clear_notes()  # the history is per session

        self.session = Session(s, self)
        self.settings_page.materials.lectures.set_recording(f"{self.session.started:%Y-%m-%d_%H-%M-%S}.txt")
        self.session.level.connect(lambda k, v: self.src[k].bar.set_level(v))
        self.session.source_state.connect(lambda k, st, tip: self.src[k].set_state(st, tip))
        self.session.message.connect(self._on_session_message)
        self.session.stt_state.connect(self._on_stt_state)
        self.session.partial.connect(lambda src, ts, text: self.page.transcript.set_partial(ts, src, text))
        self.session.final.connect(self._on_final)
        self.session.formatted.connect(
            lambda uid, text: self.page.transcript.update_line(uid, text, self.session._by_id[uid]["raw"]))
        self.session.merged.connect(self._on_merged)
        self.session.groq_event.connect(self._on_groq_event)
        self.session.groq_key_switched.connect(self._on_groq_key_switched)
        self.session.live_key_switched.connect(self._on_live_key_switched)
        self.groq_usage.session_requests, self.groq_usage.session_audio = 0, 0.0
        fmt = self.session.formatter
        self._apply_formula_provider()
        fmt.usage.connect(lambda kind, u: self._on_usage("formulas", kind, u))
        fmt.limits.connect(self._on_limits)
        fmt.gemini_event.connect(self._on_gemini_event)
        self.gemini_usage.session_requests = 0
        self.usage = UsageStats()
        self._refresh_usage()
        self._probe_limits()
        self.page.transcript.clear_all()
        self.page.transcript_info.setText("")
        self.history.clear()
        self._cleared_answers = []
        self.view_index = -1
        self._forget_before = 0
        self._session_started = datetime.now()
        self._export_folder = ""
        self.shots.clear()
        self._shots_cleared = False
        self._refresh_shots()
        self.page.set_history(0, 0)
        self.page.set_hotkeys(s.hotkeys)
        self.page.clear_answer()
        self.page.set_state("Ответ")
        self.pin_btn.blockSignals(True)
        self.pin_btn.setChecked(s.always_on_top)
        self.pin_btn.blockSignals(False)
        self.transcript_btn.blockSignals(True)
        self.transcript_btn.setChecked(s.transcript_visible)
        self.transcript_btn.blockSignals(False)
        self.page.transcript_card.setVisible(s.transcript_visible)
        self.pause_btn.setIcon(icons.icon("pause"))
        self.tray_pause.setText("Пауза")
        self._update_mute_ui()

        self._show_session()
        if s.window_mode == "floating" and s.session_geometry:
            self.restoreGeometry(QByteArray.fromBase64(s.session_geometry.encode()))
        elif s.window_mode == "floating":
            self._resize_fit(SESSION_SIZE)
        self._apply_window_mode()
        self._apply_window_prefs()
        self.session.start()
        self._start_hotkeys()
        self._prepare_claude()
        self.tg.session_changed("start")

    def end_session(self) -> None:
        if not self.session:
            return
        if not self._docked():
            self.settings.session_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self.settings.save()
        if self.hotkeys:
            self.hotkeys.stop()
            self.hotkeys = None
        self._tick.stop()
        self.claude.shutdown()
        self._claude_started = False
        self._pending_question = None
        self.session.stop()
        self.session.deleteLater()
        self.session = None
        self.settings_page.materials.lectures.set_recording("")
        self.tg.session_changed("end")
        self.busy.hide()
        self.banner.hide()
        winstyle.set_topmost(self, False)
        self.setWindowOpacity(1.0)
        self._wide_settings = None
        self._show_setup()
        self._apply_window_mode()
        if not self.isVisible():
            self.showNormal()
        # enumerating audio devices blocks for a moment: do it after the window has repainted
        QTimer.singleShot(600, lambda: self.session is None and self.settings_page.devices.refresh())
        self._resize_fit(SETUP_SIZE)
        QTimer.singleShot(80, lambda: self.session is None and self._resize_fit(SETUP_SIZE))
        QTimer.singleShot(400, self._nudge_size)

    def _apply_session_settings(self) -> None:
        s = self.settings
        old = (s.loopback_enabled, s.loopback_device, s.mic_enabled, s.mic_device)
        old_keys = dict(s.hotkeys)
        old_provider = s.llm_provider
        self.settings_page.apply_to(s)
        s.save()
        self.settings_page.devices.stop_tests()
        if self.page.shot_open != s.shot_open:
            self.page.shot_open = s.shot_open
            self._refresh_shots()
        if old_provider != s.llm_provider:
            if self._active_entry:
                self.stop_answer()
            self.assistants[old_provider].shutdown()
            self._claude_started = False
            self._forget_before = 0
            self._reset_limits()
            self.banner.show_message(f"Ответы теперь даёт {self._ai()}.", "info", 5000)
        self._apply_formula_provider()
        self._apply_cursor()
        new = (s.loopback_enabled, s.loopback_device, s.mic_enabled, s.mic_device)
        if self._captures_suspended or new != old:
            self.session.restart_captures()
        self.session.set_languages(s.languages)
        self.session.set_chunking(s.groq_chunk)
        self.session.set_live_chunking(s.live_chunk)
        self.session.set_stt_chain(s.stt_chain(), s.groq_api_key, s.groq_model)
        self._apply_groq_keys()
        self.session.set_local_model(s.whisper_model)
        self.session.set_math(s.math_speech, s.math_formulas, s.stt_terms)
        if s.hotkeys != old_keys:
            self._start_hotkeys()
        self.page.set_hotkeys(s.hotkeys)
        self.pin_btn.blockSignals(True)
        self.pin_btn.setChecked(s.always_on_top)
        self.pin_btn.blockSignals(False)
        self._apply_window_prefs()
        self._prepare_claude()
        self._show_session()
        self._restore_after_settings()
        self._apply_window_mode()
        if self.view_index >= 0:
            self._render_entry(self.history[self.view_index])

    def _suspend_capture_for_refresh(self) -> None:
        if self.session and self.session.captures:
            self.session.stop_captures()
            self._captures_suspended = True

    # ================= docked / floating =================
    def _docked(self) -> bool:
        return self.session is not None and self.settings.window_mode == "docked"

    def _apply_window_mode(self) -> None:
        """Docked: no title bar, fixed place on screen. Floating (and the setup page): a normal window."""
        docked = self._docked()
        self.dock_btn.blockSignals(True)
        self.dock_btn.setChecked(docked)
        self.dock_btn.blockSignals(False)
        self.grip.setVisible(True)
        if not docked:
            winstyle.set_rounded(self, True)
        if docked:
            size = self.settings.dock_size
            self._placing = True
            if self._wide_settings is not None:
                pass  # the settings page is open and keeps its own width
            elif len(size) == 2:
                self.resize(int(size[0]), int(size[1]))
            else:
                a = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
                self.resize(SESSION_SIZE.width(), min(SESSION_SIZE.height(), a.height() - 2 * DOCK_GAP_CENTER))
            self._placing = False
            self._place_docked()
            QTimer.singleShot(50, self._place_docked)  # Qt shifts a re-framed window by the old title bar
        else:
            QTimer.singleShot(50, self._keep_frame_on_screen)
        self._sync_bubble()

    def _place_docked(self) -> None:
        if not self._docked():
            return
        screen = self.screen() or QGuiApplication.primaryScreen()
        a = screen.availableGeometry()
        pos = self.settings.dock_position
        mx = DOCK_GAP
        my = DOCK_GAP if pos.startswith(("top", "bottom")) else DOCK_GAP_CENTER
        self._placing = True
        w, h = min(self.width(), a.width() - 2 * mx), min(self.height(), a.height() - 2 * my)
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        if "left" in pos:
            x = a.left() + mx
        elif "right" in pos:
            x = a.right() - w - mx + 1
        else:
            x = a.center().x() - w // 2
        if pos.startswith("top"):
            y = a.top() + my
        elif pos.startswith("bottom"):
            y = a.bottom() - h - my + 1
        else:
            y = a.center().y() - h // 2
        self.move(x, y)
        self._placing = False
        winstyle.set_rounded(self, pos == "center")

    def _nudge_size(self) -> None:
        """After the native window is re-created Qt and Windows can disagree about the client size by a few pixels
        (fractional scaling), and the layout stays clipped on the right. A real resize makes both sides agree."""
        if not self.isVisible():
            return
        self._placing = True
        w, h = self.width(), self.height()
        self.resize(w + 1, h)
        self.resize(w, h)
        self._placing = False
        if self._docked():
            self._place_docked()
        else:
            self._keep_frame_on_screen()

    def _keep_frame_on_screen(self) -> None:
        """A window that just got its title bar back may stick out of the screen (title bar above the top)."""
        if self._docked() or not self.isVisible():
            return
        a = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        f, g = self.frameGeometry(), self.geometry()
        extra_w, extra_h = f.width() - g.width(), f.height() - g.height()
        w, h = min(g.width(), a.width() - extra_w), min(g.height(), a.height() - extra_h)
        if (w, h) != (g.width(), g.height()):
            self.resize(w, h)
            f = self.frameGeometry()
        x = max(a.left(), min(f.left(), a.right() - f.width() + 1))
        y = max(a.top(), min(f.top(), a.bottom() - f.height() + 1))
        if (x, y) != (f.left(), f.top()):
            self.move(x, y)

    def _settings_width(self) -> int:
        content = self.settings_page.widget()
        return content.minimumSizeHint().width() + self.settings_page.verticalScrollBar().sizeHint().width() + 4

    def _settings_min_width(self) -> int:
        return max(SETTINGS_MIN_WIDTH, self._settings_width())

    def _widen_for_settings(self) -> None:
        """The settings cards need more width than the compact session window: widen it while they are open."""
        need = self._settings_min_width()
        if self.width() >= need:
            return
        self._wide_settings = self.size()
        self._placing = True
        self.resize(need, self.height())
        self._placing = False
        if self._docked():
            self._place_docked()
        else:
            self._keep_frame_on_screen()

    def _restore_after_settings(self) -> None:
        size, self._wide_settings = self._wide_settings, None
        if size is None:
            return
        self._placing = True
        self.resize(size)
        self._placing = False
        if self._docked():
            self._place_docked()

    def _toggle_dock(self, on: bool) -> None:
        if on and not self._docked():  # remember where the floating window was
            self.settings.session_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self.settings.window_mode = "docked" if on else "floating"
        self.settings.save()
        self.settings_page.win_mode.set_value(self.settings.window_mode)
        self.settings_page._update_mode_hint()
        if not on and self.settings.session_geometry:
            self._apply_window_mode()
            self.restoreGeometry(QByteArray.fromBase64(self.settings.session_geometry.encode()))
        else:
            self._apply_window_mode()

    def _on_dock_resized(self) -> None:
        if self._docked() and self.isVisible() and self._wide_settings is None:
            self.settings.dock_size = [self.width(), self.height()]
            self.settings.save()
            self._place_docked()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.grip.move(self.width() - self.grip.width(), self.height() - self.grip.height())
        self.grip.raise_()
        if hasattr(self, "banner"):
            self.banner.reposition()
        if self._docked() and not self._placing and not self._reframing:
            self._dock_timer.start()

    def _sync_bubble(self) -> None:
        hidden = not self.isVisible() or self.isMinimized()
        if not hidden:
            self._bubble_dismissed = False  # «Убрать значок» lasts until the window comes back
        want = (self._docked() and self.settings.show_bubble and hidden and not self._quitting
                and not self._reframing and not self._bubble_dismissed)
        if want and not self.bubble.isVisible():
            self.bubble.place(self.settings.bubble_pos, self.screen() or QGuiApplication.primaryScreen())
            self.bubble.show()
            winstyle.exclude_from_capture(self.bubble, self.settings.hide_from_capture)
        elif not want and self.bubble.isVisible():
            self.bubble.hide()

    def _restore_from_bubble(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._docked():
            self._place_docked()

    def _on_bubble_moved(self, x: int, y: int) -> None:
        self.settings.bubble_pos = [x, y]
        self.settings.save()

    def _bubble_hide_once(self) -> None:
        self._bubble_dismissed = True
        self._sync_bubble()

    def _bubble_off(self) -> None:
        self.settings.show_bubble = False
        self.settings.save()
        self.settings_page.bubble.setChecked(False)
        self._sync_bubble()  # no system notification: it would show up on a shared screen

    # ================= window behaviour =================
    EDGE = 6  # px at the border of a floating window that resize it

    def _minimize(self) -> None:
        """Docked: hide (the bubble / tray / hotkey bring it back). Otherwise: a normal minimize to the taskbar."""
        self.overlay.cancel() if self.overlay.isVisible() else None
        if self._docked() or self.settings.hide_taskbar:
            self.hide()
        else:
            self.showMinimized()

    def _edges(self, p) -> Qt.Edge:
        e = Qt.Edge(0)
        if self._docked():
            return e
        if p.x() <= self.EDGE:
            e |= Qt.Edge.LeftEdge
        elif p.x() >= self.width() - self.EDGE:
            e |= Qt.Edge.RightEdge
        if p.y() <= self.EDGE:
            e |= Qt.Edge.TopEdge
        elif p.y() >= self.height() - self.EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def mousePressEvent(self, e) -> None:
        """Our own title bar: drag the window by any empty spot of the header, resize by its border."""
        if e.button() != Qt.MouseButton.LeftButton or not self.windowHandle():
            return super().mousePressEvent(e)
        p = e.position().toPoint()
        edges = self._edges(p)
        if edges:
            self.windowHandle().startSystemResize(edges)
        elif not self._docked() and p.y() < self.stack.geometry().top() and not self._clickable_at(p):
            self.windowHandle().startSystemMove()
        else:
            super().mousePressEvent(e)

    def _clickable_at(self, p) -> bool:
        """A chip or button under the mouse (they have a «clicked» signal): a press there is a click, not a drag."""
        w = self.childAt(p)
        while w is not None and w is not self:
            if hasattr(w, "clicked") and not (w is self.logo and not self.logo.active):  # the setup logo drags
                return True
            w = w.parentWidget()
        return False

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self._styled:
            self._styled = True
            winstyle.style_window(self)
        QTimer.singleShot(0, self._apply_window_prefs)
        QTimer.singleShot(150, self._apply_window_prefs)  # Qt may reset topmost while finishing the show
        QTimer.singleShot(0, self._sync_bubble)
        if self._docked():
            QTimer.singleShot(0, self._place_docked)

    def _apply_window_prefs(self) -> None:
        in_session = self.session is not None
        winstyle.exclude_from_capture(self, self.settings.hide_from_capture)
        winstyle.set_topmost(self, in_session and self.settings.always_on_top)
        self.setWindowOpacity(self.settings.opacity if in_session else 1.0)
        winstyle.set_taskbar_hidden(self, self.settings.hide_taskbar)

    def _on_window_pref(self, name: str, value: bool) -> None:
        """«Без значка на панели задач», «Обычный указатель» and «По ширине» apply the moment they are switched."""
        if getattr(self.settings, name) == value:
            return
        setattr(self.settings, name, value)
        self.settings.save()
        if name == "hide_taskbar":
            winstyle.set_taskbar_hidden(self, value)
        elif name == "answer_justify":
            self.page.answer.call("document.body.classList.toggle", "justify", value)
        else:
            self._apply_cursor()

    def _apply_cursor(self) -> None:
        """«Обычный указатель»: the pointer stays an arrow over the whole program (hand, I-beam and resize
        cursors give away the window to people watching a shared screen)."""
        self._cursor_guard.set_active(self.settings.plain_cursor)

    def _preview_opacity(self, v: float) -> None:
        if self.session:
            self.setWindowOpacity(v)

    def _toggle_pin(self, on: bool) -> None:
        self.settings.always_on_top = on
        self.settings.save()
        self.settings_page.on_top.setChecked(on)
        winstyle.set_topmost(self, on)

    def _toggle_transcript(self, on: bool) -> None:
        self.settings.transcript_visible = on
        self.settings.save()
        self.page.transcript_card.setVisible(on)

    def toggle_window(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self._restore_from_bubble()

    def _on_tray(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.toggle_window()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if self.isMinimized() and self.settings.hide_taskbar:
            # without a taskbar button a minimized window would turn into a stub above the taskbar: go to the tray
            QTimer.singleShot(0, lambda: (self.showNormal(), self.hide()))
        if hasattr(self, "tray_show"):
            self.tray_show.setText("Скрыть окно" if self.isVisible() and not self.isMinimized() else "Показать окно")
        if hasattr(self, "bubble"):
            QTimer.singleShot(0, self._sync_bubble)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        if hasattr(self, "tray_show"):
            self.tray_show.setText("Показать окно")
        if hasattr(self, "bubble"):
            QTimer.singleShot(0, self._sync_bubble)

    def closeEvent(self, e) -> None:
        if self.session and (self.settings.close_to_tray or self._docked()) and not self._quitting:
            e.ignore()
            self.hide()
            if (not self.settings.tray_hint_shown and not (self._docked() and self.settings.show_bubble)
                    and not self.settings.hide_from_capture):  # a system toast would show on a shared screen
                self.settings.tray_hint_shown = True
                self.settings.save()
                self.tray.showMessage(f"{APP_TITLE} продолжает работать",
                                      "Окно в трее. Вернуть: клик по иконке или " +
                                      (self.settings.hotkeys.get("toggle") or "меню трея"),
                                      QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        if self.session:
            self.end_session()
        self.settings_page.apply_to(self.settings)
        self.settings_page.devices.stop_tests()
        self.settings.save()
        self.claude.shutdown()
        self.bubble.hide()
        self.tray.hide()
        e.accept()
        QApplication.quit()

    def quit(self) -> None:
        self._quitting = True
        self.close()

    # ================= hotkeys =================
    def _start_hotkeys(self) -> None:
        if self.hotkeys:
            self.hotkeys.stop()
        self.hotkeys = GlobalHotkeys(self.settings.hotkeys, self)
        self.hotkeys.triggered.connect(self._on_hotkey)
        self.hotkeys.failed.connect(lambda bad: self.banner.show_message(
            "Не удалось занять горячие клавиши (заняты другой программой): " + ", ".join(bad), "warn", 15000))
        self.hotkeys.start()

    def _on_hotkey(self, name: str) -> None:
        if name == "pause":
            self.toggle_pause()
        elif name == "toggle":
            self.toggle_window()
        elif name == "snap":
            self.snap_context()
        elif name in MODE_TITLES:
            self.ask(name)

    # ---------- mute: «Они», «Я» or both ----------
    def _toggle_mute(self, kind: str) -> None:
        if not self.session:
            return
        self.session.set_muted(kind, not self.session.muted[kind])
        self._update_mute_ui()
        what = {LOOPBACK: "Звук компьютера", MIC: "Микрофон"}[kind]
        self.banner.show_message(f"{what}: {'выключен' if self.session.muted[kind] else 'снова слушаю'}", "info", 2500, log=False)

    def _update_mute_ui(self) -> None:
        """The chips show their state themselves (source_state); nothing else to sync."""

    def toggle_pause(self) -> None:
        if not self.session:
            return
        paused = not self.session.paused
        self.session.set_paused(paused)
        self.pause_btn.setIcon(icons.icon("play" if paused else "pause", theme.WARN if paused else theme.TEXT))
        self.pause_btn.setToolTip("Продолжить запись" if paused else "Пауза записи")
        self.tray_pause.setText("Продолжить" if paused else "Пауза")
        self.tg.session_changed("pause")
        if paused:
            self.banner.show_message("Запись на паузе", "info", log=False)
        elif self.banner.text() == "Запись на паузе":
            self.banner.hide()

    # ================= transcript =================
    def _on_stt_state(self, text: str, busy: bool) -> None:
        self.busy.setVisible(busy)
        color = chip_color(text, busy)
        self._stt_text, self._stt_color = text, color
        self.whisper_chip.set(text, color)
        if self.stt_popup.isVisible():
            self.stt_popup.set_engine(text, color)
        self._refresh_usage()

    def _on_final(self, uid: int, src: str, ts: str, text: str) -> None:
        self.page.transcript.add_final(uid, ts, src, text)
        self._update_transcript_info()
        self._auto_check(src, text)

    def _auto_check(self, src: str, text: str) -> None:
        s = self.settings
        if not s.auto_answer or (s.auto_answer_source == "them" and src != LOOPBACK)                 or (s.auto_answer_source == "me" and src != MIC):
            return
        if self._auto_q:  # the speaker goes on: the question may continue, wait for a pause
            if len(self._auto_q) < 600:
                self._auto_q += " " + text.strip()
            self._auto_timer.start(2200)
        elif questions.is_question(text):
            self._auto_q, self._auto_since = text.strip(), time.monotonic()
            self._auto_timer.start(2200)

    def _auto_fire(self) -> None:
        q = self._auto_q
        if not q or not self.session or not self.settings.auto_answer:
            self._auto_q = ""
            return
        if self._active_entry:  # an answer is still coming: try again a bit later, give up after half a minute
            if time.monotonic() - self._auto_since < 30:
                self._auto_timer.start(3000)
            else:
                self._auto_q = ""
            return
        self._auto_q = ""
        if time.monotonic() - self._auto_last < 12:  # not a burst of answers to every phrase
            return
        self._auto_last = time.monotonic()
        self.ask("speech", asked=q)

    def _on_merged(self, uid: int, _into: int) -> None:
        self.page.transcript.remove_line(uid)
        self._update_transcript_info()

    def start_over(self, _from_answers: bool = False) -> None:
        """The «Забыть или очистить» card; it starts with the choices made the last time."""
        if not self.session:
            return
        dlg = ForgetDialog(self._ai(), self.settings.forget_last, has_transcript=bool(self.session._live()),
                           has_answers=bool(self.history))
        dlg.rejected.connect(self.overlay.cancel)

        def go():
            c = dlg.choice()
            self.overlay.dismiss()
            self.settings.forget_last = {"transcript": c["transcript"], "answers": c["answers"], "how": c["how"]}
            self.settings.save()
            self._forget(c["transcript"], c["answers"], c["hide"])

        dlg.accepted.connect(go)
        self.overlay.open(dlg)

    def _forget(self, transcript: bool, answers: bool, hide: bool) -> None:
        if not self.session or not (transcript or answers):
            return
        self.stop_answer()
        self._auto_q = ""
        if transcript:
            if hide:
                self.session.clear()
                self.page.transcript.clear_all()
            else:
                self.session.forget()
                self.page.transcript.mark_forgotten(f"{self._ai()} забыл всё, что выше")
            self._update_transcript_info()
        if answers:
            if hide:
                self._cleared_answers += [e for e in self.history if e is not self._active_entry]
                self.history.clear()
                self.view_index = -1
                self.page.set_history(0, 0)
                self.page.set_hotkeys(self.settings.hotkeys)
                self.page.clear_answer()
                self.page.set_state("Ответ")
                self.page.set_model("")
            else:
                for e in self.history:
                    e["forgot"] = True
                if 0 <= self.view_index < len(self.history):
                    self._render_entry(self.history[self.view_index])
            self._forget_before = len(self.history)
        # the dialog itself remembers both: a fresh one, it gets back only what was not forgotten
        self.claude.restart()
        self._refresh_shots()
        what = " и ".join(w for w, on in (("транскрипт", transcript), ("ответы", answers)) if on)
        how = "убраны с экрана" if hide else "остались на экране"
        self.banner.show_message(f"{self._ai()} забыл {what}; они {how}. Материалы и скрины остаются.", "ok", 5000)
        self._update_transcript_info()

    def _update_transcript_info(self) -> None:
        if not self.session:
            return
        live = self.session._live()
        forgot = sum(1 for u in live if u.get("forgot"))
        text = plural(len(live), "фраза", "фразы", "фраз") if live else ""
        if forgot:
            text += f" · {forgot} забыто"
        self.page.transcript_info.setText(text)

    def _copy_transcript(self) -> None:
        if self.session:
            QGuiApplication.clipboard().setText(self.session.transcript_text())
            self.banner.show_message("Транскрипт скопирован", "ok", 2500, log=False)

    def _on_minutes(self, v: int) -> None:
        self.settings.minutes = v
        self.settings.save()

    # ================= Claude =================
    def _prepare_claude(self) -> None:
        rels = self.settings_page.materials.selected()
        folder = self.settings_page.materials.folder
        lecs = [materials.lecture_material(l) for l in self.settings_page.materials.lectures.selected_lectures()]
        self._materials_gen += 1
        gen = self._materials_gen
        if rels or lecs:
            self.claude_chip.set("Готовлю материалы…", theme.WARN)
        threading.Thread(target=lambda: self._materials_ready.emit(gen, materials.load_many(folder, rels) + lecs),
                         daemon=True).start()

    def _on_materials(self, gen: int, mats: list) -> None:
        if gen != self._materials_gen or not self.session:
            return
        ok = [m for m in mats if m.kind != "error"]
        bad = [m for m in mats if m.kind == "error"]
        if bad:
            self.banner.show_message("Не удалось прочитать: " + ", ".join(f"{m.rel} ({m.error})" for m in bad),
                                     "warn", 12000)
        self._materials = ok
        s = self.settings
        system = claude_cli.build_system_prompt(s.context, s.answer_language,
                                                graphics=s.answer_graphics)
        warmup = materials.build_warmup_content(ok) if ok else []
        self.claude.configure(self._ai_model(), s.claude_effort, system, warmup, materials.total_tokens(ok),
                              api_key=s.gemini_api_key)
        self._apply_gemini_keys()
        if not self._claude_started:
            self._claude_started = True
            self.claude.start()
        if self._pending_question is not None:
            q, self._pending_question = self._pending_question, None
            self.claude.ask(q)

    def _on_claude_state(self, state: str, detail: str) -> None:
        text, color = CLAUDE_STATES.get(state, (state, theme.FAINT))
        text = text.format(ai=self._ai())
        if self.page.ai != self._ai():
            self.page.set_ai(self._ai())
        tip = detail
        if state == READY and self._materials:
            n = len(self._materials)
            text += f" · {plural(n, 'материал', 'материала', 'материалов')}"
            tip = "Изучены материалы:\n" + "\n".join(m.rel for m in self._materials)
        if state == WARMING and self._materials:
            text += f" ({len(self._materials)})…"
        if state == ERROR and detail:
            self.banner.show_message(detail, "error", 0)
        elif detail.startswith("начат новый диалог"):
            self.banner.show_message(f"{self._ai()} начал новый диалог: контекст разросся. Материалы остаются.", "info", 6000)
        self.claude_chip.set(text, color, tip)
        if self._active_entry and state == WARMING and self.history and                 self.history[self.view_index] is self._active_entry:
            self.page.answer.thinking(f"{self._ai()} дочитывает материалы, вопрос отправится следом…")

    # ================= usage =================
    def _on_usage(self, source: str, kind: str, u: dict) -> None:
        self.usage.add(source, kind, u)
        self._refresh_usage()

    def _on_limits(self, info: dict) -> None:
        self.usage.set_limits(info)
        self._refresh_usage()

    def _refresh_usage(self) -> None:
        s = self.settings
        self.gemini_usage.custom = s.gemini_limits
        self.gemini_usage.tier = s.gemini_tier
        self.gemini_usage.key_name = s.gemini_key_name() if len(s.gemini_keys) > 1 else ""
        self.usage_chip.update_from(self.usage, self.groq_usage, s.stt_groq_mode() != "local",
                                    provider=s.llm_provider, gemini=self.gemini_usage, gemini_model=s.gemini_model)
        if self.usage_popup.isVisible():
            self._fill_usage()

    def _fill_usage(self) -> None:
        s = self.settings
        self.usage_popup.fill(self.usage, s.math_formulas, self._limits_checking, self.groq_usage,
                              s.stt_groq_mode(), self._stt_text,
                              provider=s.llm_provider, gemini=self.gemini_usage, gemini_model=s.gemini_model,
                              formula_model=self._formula_model())

    # ---------- several Groq keys ----------
    def _groq_usage_for(self, kid: str) -> GroqUsage:
        u = self._groq_usages.get(kid)
        if u is None:
            folder = Settings.path().parent
            path = folder / (f"groq_usage_{kid}.json" if kid else "groq_usage.json")
            legacy = folder / "groq_usage.json"
            if kid and not path.exists() and legacy.exists() and not self._groq_usages:
                try:  # the single-key file of earlier versions belongs to the key that was active then
                    legacy.replace(path)
                except OSError:
                    pass
            u = GroqUsage(path)
            self._groq_usages[kid] = u
        return u

    @property
    def groq_usage(self) -> GroqUsage:
        """The active Groq key's usage."""
        u = self._groq_usage_for(key_id(self.settings.groq_api_key))
        u.key_name = self.settings.groq_key_name() if len(self.settings.groq_keys) > 1 else ""
        return u

    def _apply_groq_keys(self) -> None:
        s = self.settings
        s.sync_groq_key()
        if self.session:
            self.session.stt.set_groq_keys(s.groq_keys, s.groq_key_active, s.groq_auto_key)

    def _on_groq_key_switched(self, index: int, reason: str) -> None:
        s = self.settings
        old = s.groq_key_name()
        s.groq_key_active = index
        s.sync_groq_key()
        s.save()
        self.settings_page.load_from(s)
        if reason == "wait":  # every key is out; the engine waits for this one, its own warning says so
            self._refresh_usage()
            return
        why = "отклонён Groq" if reason == "auth" else "закончился лимит"
        self.banner.show_message(f"У ключа Groq «{old}» {why} — дальше распознаёт ключ «{s.groq_key_name()}».",
                                 "info", 6000)
        self._refresh_usage()

    def _on_groq_key_picked(self, index: int) -> None:
        s = self.settings
        if index == s.groq_key_active or not 0 <= index < len(s.groq_keys):
            return
        s.groq_key_active = index
        s.sync_groq_key()
        s.save()
        self.settings_page.load_from(s)
        if self.session:
            self.session.set_stt_chain(s.stt_chain(), s.groq_api_key, s.groq_model)
            self._apply_groq_keys()
        self.banner.show_message(f"Groq: теперь ключ «{s.groq_key_name()}».", "info", 3000)
        self._refresh_usage()

    def _on_groq_event(self, ev: dict) -> None:
        self._groq_usage_for(str(ev.get("key") or key_id(self.settings.groq_api_key))).record(ev)
        self._refresh_usage()

    # ---------- several Gemini keys ----------
    def _usage_for(self, kid: str) -> GeminiUsage:
        """Spending and limits of one key (its AI Studio project), kept in gemini_usage_<id>.json."""
        u = self._gemini_usages.get(kid)
        if u is None:
            folder = Settings.path().parent
            path = folder / (f"gemini_usage_{kid}.json" if kid else "gemini_usage.json")
            legacy = folder / "gemini_usage.json"
            if kid and not path.exists() and legacy.exists() and not self._gemini_usages:
                try:  # the single-key file of earlier versions belongs to the key that was active then
                    legacy.replace(path)
                except OSError:
                    pass
            u = GeminiUsage(path)
            u.custom = self.settings.gemini_limits
            u.tier = self.settings.gemini_tier
            self._gemini_usages[kid] = u
        return u

    @property
    def gemini_usage(self) -> GeminiUsage:
        """The active key's usage."""
        return self._usage_for(key_id(self.settings.gemini_api_key))

    def _apply_gemini_keys(self) -> None:
        s = self.settings
        s.sync_gemini_key()
        for target in [self.assistants["gemini"]] + ([self.session.formatter.claude] if self.session else []):
            if hasattr(target, "set_keys"):
                target.set_keys(s.gemini_keys, s.gemini_key_active, s.gemini_auto_key)
        if self.session:
            self.session.set_live_keys(s.gemini_keys, s.gemini_key_active, s.gemini_auto_key)

    def _on_live_key_switched(self, index: int, reason: str) -> None:
        """Gemini Live moved to another AI Studio key by itself (each project has its own limits)."""
        s = self.settings
        if not 0 <= index < len(s.gemini_keys):
            return
        why = "ключ отклонён Google" if reason == "auth" else "у ключа закончился лимит"
        self.banner.show_message(f"Gemini Live: {why} — дальше распознаёт ключ «{s.gemini_keys[index][0]}».",
                                 "info", 6000)

    def _on_key_auto_switched(self, index: int, reason: str) -> None:
        s = self.settings
        old = s.gemini_key_name()
        s.gemini_key_active = index
        s.sync_gemini_key()
        s.save()
        self.settings_page.load_from(s)
        self._apply_gemini_keys()
        self.banner.show_message(f"У ключа «{old}» закончился лимит — дальше отвечает ключ «{s.gemini_key_name()}».",
                                 "info", 6000)
        self._refresh_usage()

    def _on_key_picked(self, index: int) -> None:
        s = self.settings
        if index == s.gemini_key_active or not 0 <= index < len(s.gemini_keys):
            return
        s.gemini_key_active = index
        s.sync_gemini_key()
        s.save()
        self.settings_page.load_from(s)
        self._apply_gemini_keys()
        self._apply_formula_provider()
        self.banner.show_message(f"Gemini: теперь ключ «{s.gemini_key_name()}».", "info", 3000)
        self._refresh_usage()

    def _on_gemini_event(self, ev: dict) -> None:
        u = self._usage_for(str(ev.get("key") or key_id(self.settings.gemini_api_key)))
        u.record(ev)
        if ev.get("tier") or ev.get("kind") == "limit":
            self.settings_page.set_detected_tier(u.detected_tier, u.stale_limits())
        self._refresh_usage()

    @staticmethod
    def _toggle_popup(popup) -> bool:
        """A second click on the chip closes its card. The click outside already hid the popup a moment ago
        (Qt closes popups on mouse press), so a hide that just happened counts as «it was open»."""
        if popup.isVisible() or time.monotonic() - getattr(popup, "hidden_at", 0.0) < 0.3:
            popup.hide()
            return False
        return True

    # ================= assistant switcher (Claude / Gemini) =================
    def _formula_model(self) -> str:
        s = self.settings
        if s.llm_provider == "chatgpt":
            return s.formula_model_chatgpt
        if s.llm_provider != "gemini":
            return s.formula_model_claude
        return s.formula_model_gemini or pick_lite([m for m, _ in s.gemini_models], s.gemini_model)

    def _apply_formula_provider(self) -> None:
        if self.session:
            s = self.settings
            self.session.formatter.set_provider(s.llm_provider, self._formula_model(), s.gemini_api_key)
            self._apply_gemini_keys()

    def _show_ai(self) -> None:
        if not self._toggle_popup(self.ai_popup):
            return
        s = self.settings
        self.ai_popup.load(s, f"{self.claude_chip.label.text()} · {self._ai_model()}", self.claude_chip.color)
        self.ai_popup.show_under(self.claude_chip)
        winstyle.exclude_from_capture(self.ai_popup, self.settings.hide_from_capture)

    def _on_ai_switch(self, provider: str, model: str, effort: str) -> None:
        s = self.settings
        old = (s.llm_provider, s.claude_model, s.gemini_model, s.chatgpt_model, s.claude_effort)
        s.llm_provider = provider or s.llm_provider
        if s.llm_provider == "gemini":
            s.gemini_model = model or s.gemini_model
        elif s.llm_provider == "chatgpt":
            s.chatgpt_model = model or s.chatgpt_model
        else:
            s.claude_model = model or s.claude_model
        s.claude_effort = effort or s.claude_effort
        s.save()
        self.settings_page.load_from(s)
        if old != (s.llm_provider, s.claude_model, s.gemini_model, s.chatgpt_model, s.claude_effort):
            self._switch_assistant(old[0])
        self._refresh_usage()

    def _switch_assistant(self, old_provider: str) -> None:
        """Applies the chosen assistant/model now; a different provider starts a new dialog with the same
        materials, screenshots and a recap of the answers so far."""
        if not self.session:
            return
        if old_provider != self.settings.llm_provider:
            prev = self.assistants.get(old_provider)
            had_answer = bool(self._active_entry)
            if had_answer:
                self.stop_answer()
            if prev is not None:
                prev.shutdown()
            self._claude_started = False
            self._forget_before = 0
            self._reset_limits()
            self.banner.show_message(f"Ответы теперь даёт {self._ai()}. Материалы, скрины и прошлые ответы "
                                     "он получит вместе со следующим вопросом.", "info", 6000)
        self._apply_formula_provider()
        self._on_materials(self._materials_gen, self._materials)  # configure (+ start) with the loaded materials

    # ================= recognition switcher =================
    def _show_stt(self) -> None:
        if not self.session or not self._toggle_popup(self.stt_popup):
            return
        self.stt_popup.load(self.settings, self._stt_text, self._stt_color, self.session.pinned)
        self.stt_popup.show_under(self.whisper_chip)
        winstyle.exclude_from_capture(self.stt_popup, self.settings.hide_from_capture)

    def _on_stt_pin(self, engine: str) -> None:
        """A way picked by hand in the recognition card: the sound goes there now; unpinned — the order again."""
        if not self.session:
            return
        self.session.set_pinned(engine)
        names = {"gemini": "Gemini Live", "groq": "Groq", "local": "Whisper на ПК"}
        if engine:
            self.banner.show_message(f"Сейчас распознаёт {names[engine]} — выбран вручную. Нажмите на булавку ещё "
                                     "раз, чтобы вернуться к порядку.", "info", 4000, log=False)
        else:
            self.banner.show_message("Распознавание снова идёт по порядку.", "info", 3000, log=False)

    def _on_stt_switch(self, order: list, off: list, groq_model: str, local_model: str, chunk: str,
                       live_chunk: str = "") -> None:
        s = self.settings
        s.stt_order, s.stt_off = list(order), list(off)
        s.groq_model = groq_model or s.groq_model
        s.whisper_model = local_model or s.whisper_model
        s.groq_chunk = chunk or s.groq_chunk
        s.live_chunk = live_chunk or s.live_chunk
        s.save()
        self.settings_page.load_from(s)
        if self.session:
            self.session.set_chunking(s.groq_chunk)
            self.session.set_live_chunking(s.live_chunk)
            self.session.set_stt_chain(s.stt_chain(), s.groq_api_key, s.groq_model)
            self._apply_groq_keys()
            self.session.set_local_model(s.whisper_model)
        self._refresh_usage()

    def _probe_limits(self, force: bool = False) -> None:
        """Claude Code reports limits only with a request: ask Haiku for one digit in the background. Codex reads
        the ChatGPT subscription windows from the account for free."""
        provider = self.settings.llm_provider
        if provider not in ("claude", "chatgpt"):
            return
        if self._limits_checking or (not force and not usage_stale(self.usage)):
            return
        self._limits_checking = True
        self._refresh_usage()
        fetch = chatgpt_api.fetch_limits if provider == "chatgpt" else claude_cli.fetch_limits
        threading.Thread(target=lambda: self._limits_ready.emit(fetch()), daemon=True).start()

    def _reset_limits(self) -> None:
        """Another assistant: the subscription windows shown belong to the previous one."""
        self.usage.limits = {}
        self.usage.limits_at = 0.0
        self._probe_limits(force=True)

    def _on_chatgpt_checked(self, r: dict) -> None:
        s = self.settings
        if r.get("state") == "ready":
            s.chatgpt_plan = r.get("plan") or s.chatgpt_plan
            if r.get("models"):
                s.chatgpt_models = [list(m) for m in r["models"]]
            if r.get("limits") and s.llm_provider == "chatgpt":
                self.usage.set_limits(r["limits"])
                self._refresh_usage()

    def _on_probe_done(self, info) -> None:
        self._limits_checking = False
        if info:
            self.usage.set_limits(info)
        self._refresh_usage()

    # ---------- notifications ----------
    def _toast_bottom(self) -> int:
        """Bottom of the window, over the lower part of the answer card: the answer starts at the top, so the ask
        buttons, the question field and the newest transcript lines stay uncovered."""
        return self.height() - 16

    def _log_note(self, text: str, kind: str, action) -> None:
        last = self._notes[-1] if self._notes else None
        now = time.time()
        if last and last["text"] == text and now - last["t"] < 120:  # the same message again: one row, ×N
            last["count"] = last.get("count", 1) + 1
            last["t"], last["action"] = now, action
        else:
            self._notes.append({"t": now, "text": text, "kind": kind, "action": action, "count": 1})
            del self._notes[:-200]
        if self.notes_popup.isVisible():  # seen right away
            self.notes_popup.fill(self._notes)
        else:
            self._unread.append(kind)  # every notification counts, a repeat of the same one too
        self._update_bell()

    def _action_used(self, action) -> None:
        """A «Перезапустить…» button was pressed (in the toast or in the list): that button is gone everywhere."""
        changed = False
        for n in self._notes:
            if n.get("action") is action:
                n["action"] = None
                changed = True
        if changed and self.notes_popup.isVisible():
            self.notes_popup.fill(self._notes)

    def _apply_notify_mode(self) -> None:
        mode = self.settings.notify_mode if self.settings.notify_mode in ("all", "quiet", "silent") else "all"
        self.banner.mode = mode
        self.bell.set_mode(mode)
        self.notes_popup.set_mode(mode)

    def _set_notify_mode(self, mode: str) -> None:
        self.settings.notify_mode = mode
        self.settings.save()
        self._apply_notify_mode()
        self._unread.clear()  # what came before the switch counts as seen
        self._update_bell()

    def _update_bell(self) -> None:
        mode = self.banner.mode
        new = [{"kind": k} for k in self._unread]
        if mode == "quiet":  # the toasts stay, the counter does not
            new = []
        elif mode == "silent":  # only failures are worth a number
            new = [e for e in new if e["kind"] == "error"]
        order = ["info", "ok", "warn", "error"]
        worst = max((e["kind"] for e in new), key=lambda k: order.index(k) if k in order else 0, default="info")
        self.bell.set_unread(len(new), worst)

    def _clear_notes(self) -> None:
        self._notes.clear()
        self._unread.clear()
        self._update_bell()

    def _show_notes(self) -> None:
        if not self._toggle_popup(self.notes_popup):
            return
        self.notes_popup.fill(self._notes)
        self._unread.clear()
        self._update_bell()
        self.notes_popup.show_under(self.bell)
        winstyle.exclude_from_capture(self.notes_popup, self.settings.hide_from_capture)

    def _show_usage(self) -> None:
        if not self._toggle_popup(self.usage_popup):
            return
        self._fill_usage()
        self.usage_popup.show_under(self.usage_chip)
        winstyle.exclude_from_capture(self.usage_popup, self.settings.hide_from_capture)
        self._probe_limits()

    def _on_context(self, tokens: int) -> None:
        self.claude_chip.setToolTip(f"Контекст диалога: ≈{tokens // 1000} тыс. токенов")

    def ask(self, mode: str, asked: str = "", tg_note: str | None = None) -> None:
        """tg_note: asked from the Telegram bot (its text for «note», "" for the buttons): the field stays as it is."""
        if not self.session:
            return
        if tg_note is not None:
            note = tg_note
        else:
            note = "" if asked else self.page.note.text().strip()  # an auto answer leaves the field alone
        minutes = self.page.minutes.value()
        with_text = mode in ("speech", "both", "note")
        with_screen = mode in ("screen", "both")
        transcript, header = self.session.transcript_for_prompt(minutes) if with_text else ("", "")
        if mode == "note" and not note:
            mode = "speech"
        quiet = tg_note is not None and self.settings.tg_quiet  # asked from the phone: the PC stays as it is
        if mode == "speech" and not transcript and not note and not self.shots:
            if not quiet:
                self._show_window_for_answer()
            span = f"За последние {minutes} мин" if minutes else "Пока"
            self.page.answer.message(f"{span} в транскрипте ничего нет. Подождите, пока появится "
                                     "речь, увеличьте число минут, напишите вопрос или спросите по экрану.", "warn")
            self.page.set_state("Нет транскрипта", theme.WARN)
            return
        self._last_ask = (mode, note)
        self._request_id += 1
        rid = self._request_id
        entry = {"title": "Автоответ" if asked else MODE_TITLES[mode], "time": datetime.now().strftime("%H:%M"), "md": "", "error": "",
                 "status": "thinking", "seconds": 0.0, "note": note}
        self.history.append(entry)
        self._active_entry = entry
        self.view_index = len(self.history) - 1
        self._ask_started = time.monotonic()
        if not asked and tg_note is None:
            self.page.note.clear()
        self.page.set_model("")
        self.page.set_history(self.view_index, len(self.history))
        self.page.set_busy(True)
        self._tick.start()
        self._update_thinking()
        if not quiet:
            self._show_window_for_answer()
        self.page.answer.thinking("Делаю скриншот…" if with_screen else f"{self._ai()} думает…")
        q = {"transcript": transcript, "header": header, "minutes": minutes, "note": note, "asked": asked,
             "title": entry["title"],
             "lang": claude_cli.answer_language(self.settings.answer_language, note, transcript)}
        if with_screen:
            threading.Thread(target=self._grab, args=(rid,), daemon=True).start()
            self._pending_meta = (rid, q)
        else:
            self._send(q, None)

    def _grab(self, rid: int) -> None:
        try:
            img = screenshot.grab()
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            self._shot_ready.emit(rid, base64.b64encode(buf.getvalue()).decode(), "")
        except Exception as e:  # noqa: BLE001
            self._shot_ready.emit(rid, "", str(e))

    def _on_shot(self, rid: int, b64: str, err: str) -> None:
        meta = getattr(self, "_pending_meta", None)
        if rid != self._request_id or not meta or meta[0] != rid or not self._active_entry:
            return
        if err:
            self._fail_entry(f"Не удалось сделать скриншот: {err}")
            return
        self._send(meta[1], b64)

    def _send(self, q: dict, b64: str | None) -> None:
        if b64:  # the screen of «По экрану» / «Речь + экран» joins the strip like a saved screenshot
            self._add_shot(b64, datetime.now().strftime("%H:%M:%S"), ask=q.get("title", ""))
        content = claude_cli.build_question(q["transcript"], q["minutes"], b64, q["note"], q["header"], q["lang"],
                                            context_shots=len(self.shots), asked=q.get("asked", ""))
        if self.claude.state != WARMING:
            self.page.answer.thinking(f"{self._ai()} думает…")
        if not self._claude_started:
            self._pending_question = content
            self.page.answer.thinking("Готовлю материалы, вопрос отправится следом…")
            return
        self.claude.ask(content)

    def _update_thinking(self) -> None:
        e = self._active_entry
        if not e:
            self._tick.stop()
            return
        secs = time.monotonic() - self._ask_started
        verb = f"{self._ai()} отвечает" if e["md"] else f"{self._ai()} думает"
        self.page.set_state(f"{verb} · {e['title']} · {secs:.0f} с", theme.ACCENT)

    def _on_delta(self, chunk: str) -> None:
        e = self._active_entry
        if not e:
            return
        e["md"] += chunk
        e["status"] = "streaming"
        if self.history and self.view_index == len(self.history) - 1 and self.history[-1] is e:
            self.page.answer.set_markdown(e["md"], streaming=True)

    def _on_done(self, text: str, seconds: float) -> None:
        if self._verifying:
            self._verifying = ""
            took = f"{seconds:.1f}".replace(".", ",")
            self.banner.show_message(f"{self._ai()} снова работает: ответ получен за {took} с.", "ok", 5000)
        e = self._active_entry
        if not e:
            return
        e.update(md=text, status="done", seconds=seconds)
        e["model_id"] = self.claude.last_model or self.claude.model
        e["model"] = self._model_label(self.claude.provider, e["model_id"])
        self._finish_entry()

    def _on_failed(self, text: str) -> None:
        retry = self._active_entry is not None
        again, self._verifying = bool(self._verifying), ""
        if self._active_entry:
            self._fail_entry(text)
        low = text.lower()
        if "лимит" in low or "ключ" in low:  # a restart does not help: the message says what to do
            self.banner.show_message(text, "error", 15000)
            return
        label = f"Перезапустить {self._ai()}" + (" ещё раз" if again else "") + (" и повторить" if retry else "")
        # the answer card already shows the full error: the toast only offers the fix
        short = f"{self._ai()} не ответил." if retry else text
        if again:
            short = f"После перезапуска {self._ai()} всё ещё не работает." + ("" if retry else f" {text}")
        self.banner.show_message(short, "error", 15000, action=(label, lambda: self._restart_assistant(retry)))

    def _restart_assistant(self, retry: bool) -> None:
        """«Перезапустить Gemini/Claude»: a fresh connection (Claude Code: a new process), then the same question."""
        if not self.session:
            return
        self.claude.restart()
        last = getattr(self, "_last_ask", None)
        if retry and last:  # the repeated question is the check: its answer or its error says if it works now
            self._verifying = "retry"
            mode, note = last
            self.page.note.setText(note)
            self.ask(mode)
        else:  # a real short request to the same model, in the background
            self._verifying = "check"
            s = self.settings
            provider, ai = s.llm_provider, self._ai()
            self.banner.show_message(f"{ai} перезапущен, проверяю, отвечает ли он…", "info", 0, log=False)

            def work():
                if provider == "gemini":
                    r = model_test.test_gemini(s.gemini_api_key, s.gemini_model)
                elif provider == "chatgpt":
                    r = model_test.test_chatgpt(s.chatgpt_model)
                else:
                    r = model_test.test_claude(s.claude_model)
                detail = f"ответ за {r['seconds']:.1f} с".replace(".", ",") if r["ok"] else r["error"]
                try:
                    self._verified.emit(provider, r["ok"], detail)
                except RuntimeError:
                    pass

            threading.Thread(target=work, daemon=True).start()

    def _on_session_message(self, text: str, kind: str, ms: int) -> None:
        if text.startswith("Gemini Live") and kind in ("warn", "error") and self.session:
            self.banner.show_message(text, kind, ms, action=("Перезапустить Gemini Live", self._restart_live))
        elif "Groq" in text and kind in ("warn", "error") and self.session:
            self.banner.show_message(text, kind, ms, action=("Перезапустить Groq", self._restart_groq))
        else:
            self.banner.show_message(text, kind, ms)

    def _restart_live(self) -> None:
        """«Перезапустить Gemini Live»: forget the last error, then check that a stream opens with the key."""
        if not self.session:
            return
        self.session.restart_live()
        s = self.settings
        key, langs = s.gemini_api_key, list(s.languages)
        self.banner.show_message("Gemini Live перезапущен, проверяю связь и ключ…", "info", 0, log=False)

        def work():
            from recapybara.audio import gemini_live
            ok, text = gemini_live.check(key, langs) if key else (False, "ключ Gemini не указан")
            try:
                self._verified.emit("live", ok, text)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _restart_groq(self) -> None:
        """«Перезапустить Groq»: a fresh connection, then a check of the key (it costs no audio limit)."""
        if not self.session:
            return
        self.session.stt.restart_groq()
        s = self.settings
        key, model = s.groq_api_key, s.groq_model
        self.banner.show_message("Groq перезапущен, проверяю связь и ключ…", "info", 0, log=False)

        def work():
            from recapybara.audio.groq_stt import GroqClient, GroqError
            try:
                text = GroqClient(key, model).check()
                ok = "недоступна" not in text
            except GroqError as e:
                ok, text = False, str(e)
            try:
                self._verified.emit("groq", ok, text)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_verified(self, what: str, ok: bool, detail: str) -> None:
        """The check after a restart: «works again» (the restart button is already gone) or «still not working»
        with a fresh restart button."""
        if not self.session:
            return
        if what == "live":
            if ok:
                self.banner.show_message("Gemini Live снова работает: следующая фраза пойдёт в Gemini.", "ok", 5000)
            else:
                self.banner.show_message(f"После перезапуска Gemini Live всё ещё не работает: {detail}", "error",
                                         15000, action=("Перезапустить Gemini Live ещё раз", self._restart_live))
            return
        if what == "groq":
            if ok:
                self.banner.show_message("Groq снова работает: ключ принят, следующая фраза пойдёт в Groq.", "ok", 5000)
            else:
                self.banner.show_message(f"После перезапуска Groq всё ещё не работает: {detail}", "error", 15000,
                                         action=("Перезапустить Groq ещё раз", self._restart_groq))
            return
        if self._verifying != "check" or what != self.settings.llm_provider:
            return
        self._verifying = ""
        ai = self._ai()
        if ok:
            self.banner.show_message(f"{ai} снова работает: {detail}.", "ok", 5000)
        else:
            self.banner.show_message(f"После перезапуска {ai} всё ещё не работает: {detail}", "error", 15000,
                                     action=(f"Перезапустить {ai} ещё раз", lambda: self._restart_assistant(False)))

    def _on_cancelled(self) -> None:
        if self._active_entry:
            self._active_entry["status"] = "cancelled"
            self._finish_entry()

    def _fail_entry(self, text: str) -> None:
        self._active_entry.update(status="error", error=text)
        self._finish_entry()

    def _finish_entry(self) -> None:
        e, self._active_entry = self._active_entry, None
        self._tick.stop()
        self.page.set_busy(False)
        if self.history and self.history[self.view_index] is e:
            self._render_entry(e)
        if e is not None:
            self.tg.finished(e)

    def _model_label(self, provider: str, model_id: str) -> str:
        """«Claude Sonnet 5.5» / «Gemini 3.8 Flash» from the id the server answered with."""
        names = {m: n for m, n in self.settings.gemini_models + self.settings.chatgpt_models}
        if provider == "chatgpt":  # «GPT-6.1 Terra», «GPT-6 Luna»
            import re
            name = names.get(model_id) or model_id.replace("gpt-", "GPT-")
            return re.sub(r"^(GPT-[\d.]+)[- ](\w)", lambda m: f"{m.group(1)} {m.group(2).upper()}", name)
        if model_id in names:
            return names[model_id]
        mid = model_id.split("/")[-1]
        if provider == "claude" and not mid.startswith("claude"):
            mid = "claude-" + mid
        words = []
        for part in mid.split("-"):
            if part.isdigit() and words and words[-1][-1].isdigit():
                words[-1] += "." + part           # claude-sonnet-5-5 -> Sonnet 5.5
            elif part.isdigit() and len(part) >= 6:
                continue                          # date stamp like 20250929
            else:
                words.append(part if part[:1].isdigit() else part.capitalize())
        return " ".join(words).replace("Flash Lite", "Flash-Lite")

    def _render_entry(self, e: dict) -> None:
        status = e["status"]
        self.page.set_model(e.get("model", "") if status == "done" else "",
                            f"Ответила модель {e.get('model_id', '')}" if e.get("model_id") else "")
        if status in ("thinking", "streaming"):
            if e["md"]:
                self.page.answer.set_markdown(e["md"], streaming=True)
            else:
                self.page.answer.thinking(f"{self._ai()} думает…")
            self._update_thinking()
            return
        if e["md"]:
            self.page.answer.set_markdown(e["md"], to_top=False)
            if e["error"]:
                self.page.answer.append_message(e["error"], "error")
        elif e["error"]:
            self.page.answer.message(e["error"], "error")
        else:
            self.page.answer.message("Ответ остановлен.", "info")
        label = {"done": f"{e['title']} · {e['time']} · {e['seconds']:.1f} с",
                 "error": f"{e['title']} · ошибка", "cancelled": f"{e['title']} · остановлено"}[status]
        color = {"done": theme.OK, "error": theme.ERROR, "cancelled": theme.WARN}[status]
        if e.get("forgot"):
            label += f" · {self._ai()} его забыл"
            color = theme.FAINT
        self.page.set_state(label, color)

    def _history_step(self, step: int) -> None:
        if not self.history:
            return
        self.view_index = max(0, min(len(self.history) - 1, self.view_index + step))
        self.page.set_history(self.view_index, len(self.history))
        self._render_entry(self.history[self.view_index])

    def _show_window_for_answer(self) -> None:
        if self.settings.show_on_answer and (not self.isVisible() or self.isMinimized()):
            winstyle.show_without_focus(self)
            QTimer.singleShot(50, self._apply_window_prefs)

    def stop_answer(self) -> None:
        for s in self.shots:
            if s["dialog"] == -1:
                s["dialog"] = 0
        if self._active_entry:
            self._request_id += 1
            self.claude.cancel()
            if self._active_entry:
                self._active_entry["status"] = "cancelled"
                self._finish_entry()

    def copy_answer(self) -> None:
        if 0 <= self.view_index < len(self.history):
            e = self.history[self.view_index]
            text = e["md"] or e["error"]
            if text:
                QGuiApplication.clipboard().setText(text)
                self.banner.show_message("Ответ скопирован", "ok", 2000, log=False)

    def new_dialog(self) -> None:
        if self.session:
            self.stop_answer()
            self._forget_before = len(self.history)
            for e in self.history:
                e["forgot"] = True
            if 0 <= self.view_index < len(self.history):
                self._render_entry(self.history[self.view_index])
            self.claude.restart()
            self._refresh_shots()
            self.banner.show_message(f"Новый диалог: {self._ai()} забыл прошлые вопросы. Материалы и скрины остаются.",
                                     "info", 5000)

    # ================= «Тест моделей» =================
    def run_model_test(self) -> None:
        page = self.settings_page
        jobs = []
        for m, name in CLAUDE_MODELS.items():
            jobs.append((f"claude:{m}", "Claude · подписка Claude Code", name, m,
                         lambda m=m: model_test.test_claude(m)))
        gkey = page.gemini_key.text().strip()
        if gkey:
            kname = page._keys[page._key_i][0] or "ключ"
            for mid, name in page._gemini_models:
                jobs.append((f"gemini:{mid}", f"Gemini · ключ «{kname}»", name or mid, mid,
                             lambda mid=mid: model_test.test_gemini(gkey, mid)))
        if page.chatgpt_state not in ("missing",):
            for mid, name in page._cx_models:
                jobs.append((f"chatgpt:{mid}", "ChatGPT · подписка через Codex", name or mid, mid,
                             lambda mid=mid: model_test.test_chatgpt(mid)))
        if gkey:
            langs = page.langs.values()
            jobs.append(("live:gemini-transcribe-live-1", f"Gemini Live · распознавание речи, ключ «{kname}»",
                         "Transcribe Live 1", "gemini-transcribe-live-1",
                         lambda: model_test.test_gemini_live(gkey, langs)))
        keys, active, _auto = page.groq_ring.result()
        rkey = keys[active][1] if keys else ""
        if rkey:
            for mid, name in GROQ_MODELS.items():
                jobs.append((f"groq:{mid}", "Groq · распознавание речи", f"Whisper {name}", mid,
                             lambda mid=mid: model_test.test_groq(rkey, mid)))
        card = ModelTestCard(jobs)
        self._model_test = {"card": card, "gemini_key": gkey, "groq_key": rkey,
                            "hidden": set(page._claude_hidden), "gone": set(), "cx_gone": set()}
        card.result.connect(self._on_model_result)
        card.all_done.connect(self._on_model_test_done)
        card.closed.connect(self.overlay.dismiss)
        self.overlay.open(card)
        card.start()

    def _on_model_result(self, jid: str, r: dict) -> None:
        t = getattr(self, "_model_test", None)
        if not t:
            return
        prov, mid = jid.split(":", 1)
        if prov == "claude":
            if r.get("limits") and self.settings.llm_provider == "claude":
                self.usage.set_limits(r["limits"])
            if r["ok"]:
                t["hidden"].discard(mid)
            elif r["kind"] == "missing" and mid != (self.settings_page.claude_model.value() or self.settings.claude_model):
                t["hidden"].add(mid)
                t["card"].mark_removed(jid)
        elif prov == "gemini":
            kid = key_id(t["gemini_key"])
            if r["ok"]:
                self._usage_for(kid).record({"kind": "ok", "model": mid, "version": r.get("model_id", ""),
                                             "tokens": r.get("tokens", 0), "key": kid})
            elif r["kind"] == "missing":
                t["gone"].add(mid)
                t["card"].mark_removed(jid)
        elif prov == "chatgpt":
            if r.get("limits") and self.settings.llm_provider == "chatgpt":
                self.usage.set_limits(r["limits"])
            current = (self.settings_page.chatgpt_model.currentData() or self.settings.chatgpt_model,
                       self.settings_page.formula_chatgpt.currentData() or self.settings.formula_model_chatgpt)
            if r["kind"] == "missing" and mid not in current:
                t["cx_gone"].add(mid)
                t["card"].mark_removed(jid)
        elif prov == "groq" and r["ok"]:
            kid = key_id(t["groq_key"])
            self._groq_usage_for(kid).record({"kind": "ok", "audio": 1.0, "billed": 10.0, "model": mid,
                                              "headers": r.get("headers") or {}, "key": kid})
        self._refresh_usage()

    def _on_model_test_done(self, results: dict) -> None:
        t = getattr(self, "_model_test", None)
        if not t:
            return
        page, s = self.settings_page, self.settings
        page._claude_hidden = sorted(t["hidden"])
        page.claude_model.set_hidden(page._claude_hidden)
        s.claude_hidden = list(page._claude_hidden)
        if t["gone"]:
            current = page.gemini_model.currentData() or s.gemini_model
            page._gemini_models = [m for m in page._gemini_models if m[0] not in t["gone"]]
            s.gemini_models = [m for m in s.gemini_models if m[0] not in t["gone"]]
            if current in t["gone"]:  # the chosen model is broken: the fastest working one takes its place
                ok = [(r["seconds"], j.split(":", 1)[1]) for j, r in results.items()
                      if j.startswith("gemini:") and r["ok"]]
                if ok:
                    current = min(ok)[1]
                    s.gemini_model = current
            page._fill_gemini_models(page._gemini_models, current)
            page._fill_formula_models(page.formula_gemini.currentData() or "")
        if t["cx_gone"]:
            page._cx_models = [m for m in page._cx_models if m[0] not in t["cx_gone"]]
            s.chatgpt_models = [list(m) for m in page._cx_models]
            page._fill_cx_models(page.chatgpt_model, page.chatgpt_model.currentData() or s.chatgpt_model)
            page._fill_cx_models(page.formula_chatgpt, page.formula_chatgpt.currentData() or s.formula_model_chatgpt)
        s.save()

    # ================= export to PDF =================
    def _answers_for_export(self) -> list[tuple[int, dict]]:
        """Every answer of the session, cleared ones first (they were before), numbered in order; each a copy with
        old = "" | "forgot" | "cleared". Only finished answers with some text."""
        out = []
        cleared = {id(e) for e in self._cleared_answers}  # by identity: two answers may have the same text
        for e in self._cleared_answers + self.history:
            old = "cleared" if id(e) in cleared else ("forgot" if e.get("forgot") else "")
            out.append(dict(e, old=old, _src=e))
        return [(i + 1, e) for i, e in enumerate(out)
                if e["status"] in ("done", "error", "cancelled") and (e["md"] or e["error"])]

    def export_answers(self) -> None:
        if getattr(self, "_exporter", None):
            self.banner.show_message("Экспорт уже идёт…", "info", 2500, log=False)
            return
        ready = self._answers_for_export()
        if not ready:
            self.banner.show_message(f"Пока нечего экспортировать: сначала спросите {self._ai()}. "
                                     "Транскрипт сохраняется своей кнопкой в карточке «Транскрипт».", "info", 5000)
            return
        current = self.history[self.view_index] if 0 <= self.view_index < len(self.history) else None
        pos = next((k for k, (_n, e) in enumerate(ready) if e["_src"] is current), len(ready) - 1)
        started = getattr(self, "_session_started", datetime.now())
        name = self._export_folder or f"Сессия {started:%Y-%m-%d %H-%M}"
        lines = self.session.transcript_counts() if self.session else (0, 0)
        fresh = sum(1 for _n, e in ready if not e["old"])
        dlg = ExportDialog(Path(self.settings.export_dir) / name, self.settings.export_open, self.settings.export_last,
                           answers=(fresh, len(ready)), current=ready[pos][0], lines=lines)
        dlg.rejected.connect(self.overlay.cancel)

        def go():
            c = dlg.choice()
            self.overlay.dismiss()
            self._run_export(c, ready, pos, started)

        dlg.accepted.connect(go)
        self.overlay.open(dlg)

    def _remember_export(self, c: dict) -> Path:
        folder: Path = c["folder"]
        self.settings.export_dir = str(folder.parent)
        self.settings.export_open = c["open_after"]
        self.settings.export_last = dict(self.settings.export_last, **c["last"])
        self.settings.save()
        self._export_folder = folder.name
        return folder

    def _run_export(self, c: dict, ready: list, pos: int, started) -> None:
        folder = self._remember_export(c)
        if c["all"]:
            chosen = ready if c["forgotten"] else [(n, e) for n, e in ready if not e["old"]]
            chosen = chosen or [ready[pos]]
        else:
            chosen = [ready[pos]]
        session = f"{started:%d.%m.%Y %H:%M}"
        rows = self.session.transcript_rows(c["forgotten"]) if self.session and c.get("transcript") else None
        just = self.settings.answer_justify
        if c["many"]:
            jobs = [(self._unique(folder / exporter.entry_file_name(n, e)), exporter.document([(n, e)], session, False, just))
                    for n, e in chosen]
            if rows:  # one PDF per answer: the transcript goes as its own file
                jobs.append((self._unique(folder / f"Транскрипт · {datetime.now():%H-%M}.pdf"),
                             exporter.transcript_document(rows, session)))
        elif len(chosen) == 1:
            n, e = chosen[0]
            fname = exporter.entry_file_name(n, e)
            if rows:
                fname = fname[:-4] + " · с транскриптом.pdf"
            jobs = [(self._unique(folder / fname), exporter.document(chosen, session, False, just, rows))]
        else:
            fname = f"Все ответы · {len(chosen)} шт{' · с транскриптом' if rows else ''} · {datetime.now():%H-%M}.pdf"
            jobs = [(self._unique(folder / fname), exporter.document(chosen, session, c["page_breaks"], just, rows))]
        self._start_export(jobs, folder, c["open_after"])

    def export_transcript(self) -> None:
        """The transcript card's own export button: the whole transcript as a PDF."""
        if getattr(self, "_exporter", None):
            self.banner.show_message("Экспорт уже идёт…", "info", 2500, log=False)
            return
        counts = self.session.transcript_counts() if self.session else (0, 0)
        if not counts[1]:
            self.banner.show_message("Транскрипт пока пуст: экспортировать нечего.", "info", 3500)
            return
        started = getattr(self, "_session_started", datetime.now())
        name = self._export_folder or f"Сессия {started:%Y-%m-%d %H-%M}"
        dlg = ExportDialog(Path(self.settings.export_dir) / name, self.settings.export_open, self.settings.export_last,
                           lines=counts, transcript_only=True)
        dlg.rejected.connect(self.overlay.cancel)

        def go():
            c = dlg.choice()
            self.overlay.dismiss()
            folder = self._remember_export(c)
            if not self.session:
                return
            rows = self.session.transcript_rows(c["forgotten"])  # with what was said meanwhile
            job = (self._unique(folder / f"Транскрипт · {datetime.now():%H-%M}.pdf"),
                   exporter.transcript_document(rows, f"{started:%d.%m.%Y %H:%M}"))
            self._start_export([job], folder, c["open_after"])

        dlg.accepted.connect(go)
        self.overlay.open(dlg)

    def _start_export(self, jobs: list, folder: Path, open_after: bool) -> None:
        self._exporter = exporter.PdfExporter(self)
        self._exporter.progress.connect(lambda i, t: self.banner.show_message(
            f"Сохраняю PDF {i} из {t}…" if t > 1 else "Сохраняю PDF…", "info", 0, log=False))
        self._exporter.finished.connect(lambda paths: self._export_done(paths, folder, open_after))
        self._exporter.failed.connect(self._export_failed)
        self._exporter.run(jobs)

    @staticmethod
    def _unique(path: Path) -> Path:
        n, stem = 2, path.stem
        while path.exists():
            path = path.with_name(f"{stem} ({n}){path.suffix}")
            n += 1
        return path

    def _export_done(self, paths: list, folder: Path, open_after: bool) -> None:
        self._exporter = None
        what = Path(paths[0]).name if len(paths) == 1 else f"{len(paths)} файлов"
        self.banner.show_message(f"PDF сохранён: {what} → {folder}", "ok", 8000)
        if open_after:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _export_failed(self, msg: str) -> None:
        self._exporter = None
        self.banner.show_message(msg, "error", 10000)

    # ================= context screenshots =================
    def snap_context(self) -> None:
        if not self.session or self._snapping:
            return
        self._snapping = True
        self.page.snap_btn.setEnabled(False)
        threading.Thread(target=self._grab_ctx, daemon=True).start()

    def _grab_ctx(self) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            img = screenshot.grab()
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            self._ctx_shot_ready.emit(base64.b64encode(buf.getvalue()).decode(), stamp, "")
        except Exception as e:  # noqa: BLE001
            self._ctx_shot_ready.emit("", stamp, str(e))

    def _on_ctx_shot(self, b64: str, stamp: str, err: str) -> None:
        self._snapping = False
        self.page.snap_btn.setEnabled(True)
        if not self.session:
            return
        if err:
            self.banner.show_message(f"Не удалось сделать скриншот: {err}", "error", 8000)
            return
        dropped = self._add_shot(b64, stamp)
        text = f"Скрин {stamp} сохранён в контекст. {self._ai()} учтёт его в следующем ответе."
        if dropped:
            text += f" Хранятся последние {MAX_CONTEXT_SHOTS}, самый старый убран."
        self.banner.show_message(text, "info", 3500)

    def _add_shot(self, b64: str, stamp: str, ask: str = "") -> bool:
        """ask: the title of the answer this screen was taken for («По экрану», «Речь + экран»); such a shot goes
        inside its own question (dialog -1 until it is sent) and is marked in the strip. True: the oldest was dropped."""
        img = QImage.fromData(base64.b64decode(b64), "JPEG")
        thumb = QPixmap.fromImage(img.scaledToHeight(30, Qt.TransformationMode.SmoothTransformation))
        self.shots.append({"b64": b64, "time": stamp, "thumb": thumb, "dialog": -1 if ask else 0, "ask": ask})
        dropped = len(self.shots) > MAX_CONTEXT_SHOTS
        if dropped:
            del self.shots[0]
        self._refresh_shots()
        return dropped

    def clear_shots(self) -> None:
        if not self.shots:
            return
        if any(s["dialog"] in (self.claude.dialog, -1) for s in self.shots):
            self._shots_cleared = True  # Claude has seen some of them: tell it to drop them
        self.shots.clear()
        self._refresh_shots()
        self.banner.show_message(f"Скрины очищены: {self._ai()} больше не будет на них опираться.", "ok", 3500)

    def _shot_state(self, s: dict) -> str:
        if s.get("off"):
            return "off"
        if s["dialog"] == -1:  # going out right now, inside its own question
            return "seen"
        return "seen" if s["dialog"] == self.claude.dialog and self.claude.asked > 0 else "pending"

    def resend_shot(self, index: int) -> None:
        """A click on a thumbnail: chosen → not chosen (stays, but is not sent); not chosen → chosen again;
        already seen → goes with the next question once more."""
        if not 0 <= index < len(self.shots):
            return
        s = self.shots[index]
        state = self._shot_state(s)
        # remembered for a moment: a double click (open large) puts this switch back
        self._last_toggle = (index, time.monotonic(), {k: s.get(k) for k in ("off", "dialog", "again", "was_seen")})
        if state == "pending":
            s["off"] = True
            msg = f"Скрин {s['time']} не выбран: со следующим вопросом не уйдёт. Нажмите ещё раз, чтобы вернуть."
        else:
            s["off"] = False
            if state == "seen" or s.get("was_seen"):
                s["dialog"], s["again"] = 0, True
            msg = f"Скрин {s['time']} уйдёт {self._ai()} со следующим вопросом."
        if state == "seen":
            s["was_seen"] = True
        self._refresh_shots()
        self.banner.show_message(msg, "info", 3000, log=False)

    def open_shot(self, index: int) -> None:
        """Double click on a thumbnail: the screenshot in the large view; ← → go through the others."""
        if not 0 <= index < len(self.shots):
            return
        last = getattr(self, "_last_toggle", None)
        if last and last[0] == index and time.monotonic() - last[1] < 1.0:  # undo the first click of the double
            shot = self.shots[index]
            for k, v in last[2].items():
                if v is None:
                    shot.pop(k, None)
                else:
                    shot[k] = v
            self._last_toggle = None
            self._refresh_shots()
            self.banner.dismiss()
        figs = [{"type": "shot", "b64": s["b64"],
                 "title": (f"Скрин из ответа «{s['ask']}» · {s['time']}" if s.get("ask") else f"Скрин в контекст · {s['time']}")}
                for s in self.shots]
        self.page.answer.open_zoom(figs, index)

    def _refresh_shots(self) -> None:
        self.page.set_shots([{"thumb": s["thumb"], "time": s["time"], "state": self._shot_state(s),
                              "ask": s.get("ask", "")} for s in self.shots])
        if getattr(self, "tg", None) is not None:
            self.tg.shots_changed()

    def _history_recap(self) -> str:
        items = []
        for e in self.history[self._forget_before:]:
            if e is self._active_entry or not e["md"].strip():
                continue
            line = f"[{e['time']}] {e['title']}"
            if e.get("note"):
                line += f". Пользователь написал: {e['note']}"
            md = e["md"].strip()
            if len(md) > 1500:
                md = md[:1500] + " …"
            items.append(line + "\nТвой ответ: " + md)
        out, total = [], 0
        for it in reversed(items[-RECAP_ENTRIES:]):
            if total + len(it) > RECAP_CHARS:
                break
            out.insert(0, it)
            total += len(it)
        return "\n\n".join(out)

    def _context_prefix(self, fresh: bool) -> list[dict]:
        """Extra blocks for the question being sent now: memory of the dialog and unseen context screenshots."""
        blocks: list[dict] = []
        d = self.claude.dialog
        if fresh:
            recap = self._history_recap()
            if recap:
                blocks.append({"type": "text", "text": "Продолжение этой же сессии: диалог был перезапущен. "
                               "Прошлые вопросы пользователя и твои ответы, опирайся на них:\n\n" + recap})
            send = [s for s in self.shots if not s.get("off") and s["dialog"] != -1]
        else:
            send = [s for s in self.shots if s["dialog"] not in (d, -1) and not s.get("off")]
            if self._shots_cleared:
                blocks.append({"type": "text", "text": "Пользователь очистил ранее сохранённые скриншоты контекста: "
                               "больше не опирайся на них."})
        self._shots_cleared = False
        for s in self.shots:
            if s["dialog"] == -1:  # goes inside the question being sent now
                s["dialog"] = d
        if send:
            blocks.append({"type": "text", "text": f"Скриншоты контекста, которые пользователь сохранил без вопроса "
                           f"({len(send)}, по времени):"})
            for s in send:
                again = " (пользователь просит посмотреть на него ещё раз)" if s.pop("again", False) else ""
                blocks.append({"type": "text", "text": f"Скрин {s['time']}{again}:"})
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                           "data": s["b64"]}})
                s["dialog"] = d
        QTimer.singleShot(0, self._refresh_shots)
        return blocks
