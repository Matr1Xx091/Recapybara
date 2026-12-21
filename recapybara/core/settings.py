import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from recapybara.core.paths import app_root

APP_NAME = "Recapybara 2.3"
MAX_RECENT_FOLDERS = 6

DEFAULT_HOTKEYS = {
    "speech": "Ctrl+1",
    "screen": "Ctrl+2",
    "both": "Ctrl+3",
    "snap": "Ctrl+4",
    "pause": "Ctrl+Shift+Space",
    "toggle": "Ctrl+0",
}

STT_MODES = {"auto": "Groq → ПК", "groq": "Только Groq", "local": "Только ПК", "gemini": "Gemini Live"}  # up to 2.2
STT_ENGINES = ("gemini", "groq", "local")  # ways to recognise speech; the user orders them and switches them off
GROQ_MODELS = {"whisper-large-v3": "large-v3", "whisper-large-v3-turbo": "large-v3-turbo"}
# how often phrases go to Groq: (cut at a short pause after, always cut after) in ms
GROQ_CHUNKS = {"short": "Чаще", "balanced": "Баланс", "long": "Реже"}
GROQ_CHUNK_MS = {"short": (2500, 6000), "balanced": (4000, 8000), "long": (7000, 15000)}
WHISPER_MODELS = {"tiny": "tiny", "base": "base", "small": "small", "medium": "medium", "large-v3-turbo": "turbo"}
LLM_PROVIDERS = {"claude": "Claude Code", "gemini": "Gemini API", "chatgpt": "ChatGPT"}
# ChatGPT models offered before the first check of Codex (the real list comes from the account)
CHATGPT_MODELS_DEFAULT = [["gpt-6-luna", "GPT-6-Luna"], ["gpt-6.1-terra", "GPT-6.1 Terra"],
                          ["gpt-6.2-sol", "GPT-6.2-Sol"], ["gpt-6.3-astra", "GPT-6.3-Astra"]]
CLAUDE_MODELS = {"haiku": "Haiku", "sonnet": "Sonnet", "opus": "Opus"}  # from the lightest to the strongest
GEMINI_TIERS = {"auto": "Авто", "free": "Free", "tier1": "Tier 1", "tier2": "Tier 2", "tier3": "Tier 3"}
GEMINI_TIER_INFO = {
    "free": "Бесплатный план: без карты, у каждой модели свой небольшой дневной и минутный лимит "
            "(Pro — самые скупые, Flash-Lite — самые щедрые). Платить ничего не нужно.",
    "tier1": "Tier 1: к проекту привязана карта (лимит счёта $250). Лимиты заметно выше бесплатных, "
             "но каждый запрос платный; не больше $10 расходов за 10 минут.",
    "tier2": "Tier 2: оплачено от $100 и прошло 3 дня с первой оплаты (лимит счёта $2 000). Лимиты высокие, "
             "запросы платные; до $200 за 10 минут.",
    "tier3": "Tier 3: оплачено от $1 000 и прошло 30 дней (лимит счёта от $20 000). Лимиты максимальные, "
             "запросы платные; до $200 за 10 минут.",
}
EFFORTS = {"low": "Быстро", "medium": "Баланс", "high": "Тщательно"}
LANGUAGES = {"uk": "Українська", "ru": "Русский", "en": "English"}
ANSWER_LANGUAGES = {"": "Как в вопросе", "ru": "Русский", "uk": "Українська", "en": "English"}
WINDOW_MODES = {"docked": "Закреплено", "floating": "Плавающее"}
# every position except "center" sticks the window right to the screen edge
DOCK_POSITIONS = {"top": "По центру, прижато к верху", "center": "По центру экрана, с отступами",
                  "bottom": "По центру, прижато к низу", "left": "Прижато к левому краю",
                  "right": "Прижато к правому краю", "top_left": "Левый верхний угол",
                  "top_right": "Правый верхний угол", "bottom_left": "Левый нижний угол",
                  "bottom_right": "Правый нижний угол"}
MINUTE_CHOICES = [1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 0]  # 0 = the whole transcript


def app_dir() -> Path:
    """Per-user folder (%APPDATA%\\Recapybara): fallback for settings when the program folder is read-only."""
    d = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _writable(folder: Path) -> bool:
    probe = folder / f".write_test_{os.getpid()}"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def default_materials_dir() -> str:
    return str(app_root() / "materials")


def default_transcript_dir() -> str:
    return str(app_root() / "transcripts")


def default_export_dir() -> str:
    return str(app_root() / "exports")


# Portable paths: folders inside the program folder are saved relative to it ("materials"), so the whole folder
# can be moved to another drive or computer. A saved outside folder that does not exist there falls back to default.
PATH_FIELDS = {"materials_dir": default_materials_dir, "transcript_dir": default_transcript_dir,
               "export_dir": default_export_dir}


def _clean_keys(keys, single: str) -> list:
    """[[name, key]] from settings.json; the single key of older versions becomes «Основной»."""
    out = []
    for k in keys if isinstance(keys, list) else []:
        if isinstance(k, list) and len(k) == 2 and isinstance(k[0], str) and isinstance(k[1], str) and k[1].strip():
            out.append([k[0].strip() or f"Ключ {len(out) + 1}", k[1].strip()])
    if not out and single:
        out = [["Основной", single]]
    return out


def to_portable(path: str) -> str:
    if not path:
        return path
    try:
        return Path(path).resolve().relative_to(app_root().resolve()).as_posix() or "."
    except (ValueError, OSError):
        return path


def from_portable(path: str, default) -> str:
    if not path:
        return default()
    p = Path(path)
    if not p.is_absolute():
        return str((app_root() / p).resolve())
    if p.exists():
        return str(p)
    return default()


@dataclass
class Settings:
    loopback_enabled: bool = True
    loopback_device: str = ""
    mic_enabled: bool = True
    mic_device: str = ""
    whisper_model: str = "small"
    stt_mode: str = "auto"  # up to 2.2 (auto | groq | local | gemini): only read once to fill stt_order / stt_off
    # recognition by priority: the first engine that works right now takes the speech, the next ones stand by
    stt_order: list = field(default_factory=lambda: ["groq", "local", "gemini"])
    stt_off: list = field(default_factory=lambda: ["gemini"])
    groq_api_key: str = ""  # the active key (kept in sync with groq_keys[groq_key_active])
    groq_keys: list = field(default_factory=list)  # [[name, key]]: several Groq keys, each its own limits
    groq_key_active: int = 0
    groq_auto_key: bool = True  # a key that ran out of its limit hands recognition to the next one
    # notifications: all | quiet (toasts, but no counter on the bell) | silent (only serious failures pop up)
    notify_mode: str = "all"
    groq_model: str = "whisper-large-v3"
    groq_chunk: str = "balanced"
    live_chunk: str = "balanced"  # Gemini Live: how long a transcript line gets (short | balanced | long)
    languages: list = field(default_factory=lambda: ["uk", "ru", "en"])
    math_speech: bool = True
    math_formulas: bool = True
    stt_terms: str = ""
    answer_language: str = ""
    claude_model: str = "sonnet"
    claude_effort: str = "low"
    claude_hidden: list = field(default_factory=list)  # Claude models the model test found unavailable
    answer_graphics: bool = True  # the assistant may draw charts, diagrams and pictures in answers
    answer_justify: bool = True  # answer text stretched to the full width (False: lines end ragged on the right)
    shot_open: bool = True  # a double click on a screenshot in the strip opens it large
    auto_answer: bool = False  # answer by itself when a question is heard in the transcript
    auto_answer_source: str = "them"  # them (sound of the computer) | all | me (microphone)
    llm_provider: str = "claude"  # claude (Claude Code subscription) | gemini (AI Studio key) | chatgpt (Codex)
    chatgpt_model: str = "gpt-6.1-terra"
    chatgpt_models: list = field(default_factory=list)  # [[id, name]] from the last check of Codex
    chatgpt_plan: str = ""  # plus | pro | … as Codex reported it
    formula_model_chatgpt: str = "gpt-6-luna"
    gemini_api_key: str = ""  # the active key (kept in sync with gemini_keys[gemini_key_active])
    gemini_keys: list = field(default_factory=list)  # [[name, key]]: several AI Studio keys, each its own limits
    gemini_key_active: int = 0
    gemini_auto_key: bool = True  # a key that ran out of its limit hands the question to the next one
    gemini_model: str = "gemini-flash-latest"
    gemini_models: list = field(default_factory=list)  # [[id, name]] from the last key check
    gemini_tier: str = "auto"  # auto | free | tier1 | tier2 | tier3 (Google has no API to ask the plan)
    gemini_limits: dict = field(default_factory=dict)  # model -> {"day": n, "minute": n} copied from AI Studio
    formula_model_claude: str = "sonnet"  # model for «Умные формулы»
    formula_model_gemini: str = ""  # "" = the lightest Flash-Lite automatically
    context: str = ""
    materials_dir: str = field(default_factory=default_materials_dir)
    materials_recent: list = field(default_factory=list)
    materials_selected: list = field(default_factory=list)
    lectures_selected: list = field(default_factory=list)  # transcript file names of past lectures
    tg_token: str = ""  # the user's own Telegram bot (from @BotFather)
    tg_chat_id: int = 0  # the one chat linked to it with /start <code>
    tg_chat_name: str = ""
    tg_auto_send: bool = True  # every answer goes to Telegram, not only those asked from the phone
    tg_show_minutes: int = 5  # how much of the transcript the «📝 Транскрипт» button shows; 0 = all
    tg_quiet: bool = False  # a question from Telegram does not bring the window up on the PC
    tg_fresh: bool = False  # before a question from Telegram the assistant forgets the previous answers
    always_on_top: bool = True
    save_transcript: bool = False
    transcript_dir: str = field(default_factory=default_transcript_dir)
    export_dir: str = field(default_factory=default_export_dir)
    export_open: bool = True
    export_last: dict = field(default_factory=dict)  # the last choices in the PDF export card
    forget_last: dict = field(default_factory=dict)  # the last choices in the «Забыть или очистить» card
    hide_from_capture: bool = True
    close_to_tray: bool = True
    show_on_answer: bool = True
    transcript_visible: bool = True
    opacity: float = 1.0
    minutes: int = 3
    hotkeys: dict = field(default_factory=lambda: dict(DEFAULT_HOTKEYS))
    session_geometry: str = ""
    tray_hint_shown: bool = False
    window_mode: str = "docked"  # docked: fixed place, no title bar; floating: normal window
    dock_position: str = "top"
    dock_version: int = 1  # 0: settings from before "top" (pinned to the edge) became the default
    dock_size: list = field(default_factory=list)  # [w, h] of the docked window, empty = default
    show_bubble: bool = True  # small round button that brings the docked window back
    bubble_pos: list = field(default_factory=list)  # [x, y], empty = right edge
    hide_taskbar: bool = False  # no taskbar button while the program runs (tray icon stays)
    plain_cursor: bool = False  # the mouse pointer never changes over the program (for screen sharing)

    def sync_gemini_key(self) -> None:
        """gemini_api_key = the active one of gemini_keys (the rest of the program reads only that)."""
        if self.gemini_keys:
            self.gemini_key_active = min(max(0, self.gemini_key_active), len(self.gemini_keys) - 1)
            self.gemini_api_key = self.gemini_keys[self.gemini_key_active][1]
        else:
            self.gemini_key_active = 0

    def gemini_key_name(self, index: int | None = None) -> str:
        i = self.gemini_key_active if index is None else index
        return self.gemini_keys[i][0] if 0 <= i < len(self.gemini_keys) else ""

    def stt_chain(self) -> list[str]:
        """The switched-on recognition engines, the most wanted first."""
        return [e for e in self.stt_order if e not in self.stt_off]

    def stt_groq_mode(self) -> str:
        """For the Groq card: local (Groq is off) | auto (the PC is after Groq) | groq (nothing after it)."""
        chain = self.stt_chain()
        if "groq" not in chain or not self.groq_api_key:
            return "local"
        return "auto" if "local" in chain[chain.index("groq"):] else "groq"

    def sync_groq_key(self) -> None:
        """groq_api_key = the active one of groq_keys."""
        if self.groq_keys:
            self.groq_key_active = min(max(0, self.groq_key_active), len(self.groq_keys) - 1)
            self.groq_api_key = self.groq_keys[self.groq_key_active][1]
        else:
            self.groq_key_active = 0

    def groq_key_name(self, index: int | None = None) -> str:
        i = self.groq_key_active if index is None else index
        return self.groq_keys[i][0] if 0 <= i < len(self.groq_keys) else ""

    @staticmethod
    def path() -> Path:
        """settings.json next to the program (travels with the folder); %APPDATA% if that folder is read-only."""
        override = os.environ.get("RECAPYBARA_SETTINGS_DIR")  # tests and a second profile
        if override:
            Path(override).mkdir(parents=True, exist_ok=True)
            return Path(override) / "settings.json"
        portable = app_root() / "settings.json"
        if portable.exists() or _writable(app_root()):
            return portable
        return app_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        path = cls.path()
        sources = [path]
        legacy = app_dir() / "settings.json"
        if not path.exists() and legacy != path and not os.environ.get("RECAPYBARA_SETTINGS_DIR"):
            sources.append(legacy)  # first start of the portable version: take over the old settings
        data = {}
        for src in sources:
            try:
                data = json.loads(src.read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                continue
        for f in fields(cls):
            if f.name in data and isinstance(data[f.name], type(getattr(s, f.name))):
                setattr(s, f.name, data[f.name])
        if isinstance(data.get("opacity"), int):
            s.opacity = float(data["opacity"])
        s.hotkeys = {**DEFAULT_HOTKEYS, **{k: v for k, v in s.hotkeys.items() if k in DEFAULT_HOTKEYS}}
        s.languages = [l for l in s.languages if l in LANGUAGES] or list(LANGUAGES)
        for name, default in PATH_FIELDS.items():
            setattr(s, name, from_portable(getattr(s, name), default))
        s.materials_selected = [p for p in s.materials_selected if isinstance(p, str)]
        s.lectures_selected = [p for p in s.lectures_selected if isinstance(p, str)] \
            if isinstance(s.lectures_selected, list) else []
        recent = []
        for p in s.materials_recent:
            if isinstance(p, str):
                full = from_portable(p, lambda: "")
                if full and Path(full).is_dir() and full not in recent:
                    recent.append(full)
        s.materials_recent = recent[:MAX_RECENT_FOLDERS]
        if s.whisper_model not in WHISPER_MODELS:
            s.whisper_model = "small"
        if s.stt_mode not in STT_MODES:
            s.stt_mode = "auto"
        if "stt_order" not in data:  # settings of 2.2 and older: the order follows the old mode
            s.stt_order, s.stt_off = {
                "auto": (["groq", "local", "gemini"], ["gemini"]),
                "groq": (["groq", "local", "gemini"], ["local", "gemini"]),
                "local": (["local", "groq", "gemini"], ["groq", "gemini"]),
                "gemini": (["gemini", "groq", "local"], []),
            }[s.stt_mode]
        order = [e for e in s.stt_order if e in STT_ENGINES]
        s.stt_order = list(dict.fromkeys(order + [e for e in STT_ENGINES if e not in order]))
        s.stt_off = [e for e in STT_ENGINES if e in s.stt_off]
        if len(s.stt_off) == len(STT_ENGINES):
            s.stt_off = [e for e in STT_ENGINES if e != s.stt_order[0]]
        if s.groq_model not in GROQ_MODELS:
            s.groq_model = "whisper-large-v3"
        s.chatgpt_models = [m for m in s.chatgpt_models if isinstance(m, list) and len(m) == 2 and m[0]]
        if not s.chatgpt_model:
            s.chatgpt_model = "gpt-6.1-terra"
        if not s.formula_model_chatgpt:
            s.formula_model_chatgpt = "gpt-6-luna"
        if s.llm_provider not in LLM_PROVIDERS:
            s.llm_provider = "claude"
        s.gemini_api_key = s.gemini_api_key.strip() or os.environ.get("GEMINI_API_KEY", "").strip()
        s.gemini_keys = _clean_keys(s.gemini_keys, s.gemini_api_key)
        s.sync_gemini_key()
        s.groq_keys = _clean_keys(s.groq_keys, s.groq_api_key.strip())
        s.sync_groq_key()
        s.gemini_models = [m for m in s.gemini_models if isinstance(m, list) and len(m) == 2]
        if not s.gemini_model:
            s.gemini_model = "gemini-flash-latest"
        if s.gemini_tier not in GEMINI_TIERS:
            s.gemini_tier = "auto"
        if s.formula_model_claude not in CLAUDE_MODELS:
            s.formula_model_claude = "sonnet"
        clean = {}
        for model, lim in s.gemini_limits.items():
            if isinstance(lim, dict):
                lim = {k: int(v) for k, v in lim.items() if k in ("day", "minute") and isinstance(v, int) and v > 0}
                if lim:
                    clean[str(model)] = lim
        s.gemini_limits = clean
        if s.groq_chunk not in GROQ_CHUNKS:
            s.groq_chunk = "balanced"
        if s.live_chunk not in GROQ_CHUNKS:
            s.live_chunk = "balanced"
        s.tg_token = s.tg_token.strip() if isinstance(s.tg_token, str) else ""
        s.tg_chat_id = s.tg_chat_id if isinstance(s.tg_chat_id, int) and s.tg_token else 0
        s.groq_api_key = s.groq_api_key.strip()
        if not s.groq_api_key:
            s.groq_api_key = os.environ.get("GROQ_API_KEY", "").strip()
        s.claude_hidden = [m for m in s.claude_hidden if m in CLAUDE_MODELS and m != s.claude_model]
        if s.claude_model not in CLAUDE_MODELS:
            s.claude_model = "sonnet"
        if s.claude_effort not in EFFORTS:
            s.claude_effort = "low"
        if s.auto_answer_source not in ("them", "all", "me"):
            s.auto_answer_source = "them"
        if s.answer_language not in ANSWER_LANGUAGES:
            s.answer_language = ""
        s.opacity = min(1.0, max(0.4, s.opacity))
        s.minutes = s.minutes if s.minutes in MINUTE_CHOICES else 3
        if s.window_mode not in WINDOW_MODES:
            s.window_mode = "docked"
        if data and data.get("dock_version", 0) < 1:  # the old default "center" floated: pin it to the top
            if s.dock_position == "center":
                s.dock_position = "top"
            s.dock_version = 1
        if s.dock_position not in DOCK_POSITIONS:
            s.dock_position = "top"
        return s

    def save(self) -> None:
        data = asdict(self)
        for name in PATH_FIELDS:
            data[name] = to_portable(data[name])
        data["materials_recent"] = [to_portable(p) for p in self.materials_recent]
        path = self.path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
