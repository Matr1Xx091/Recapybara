import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000

INSTALL_HELP = (
    "Claude Code CLI не найден.\n"
    "1) Установите Claude Code: в PowerShell выполните\n"
    "   irm https://claude.ai/install.ps1 | iex\n"
    "2) Откройте новый терминал и один раз выполните claude, чтобы войти по подписке.\n"
    "3) Нажмите «Проверить»."
)
LOGIN_HELP = (
    "Claude Code не авторизован.\n"
    "Откройте терминал, выполните claude и войдите в аккаунт с подпиской "
    "(или claude auth login). Затем нажмите «Проверить»."
)

SYSTEM_PROMPT = """Ты помощник пользователя на лекции или онлайн-собрании. Тебе приходит транскрипт речи \
(метка «Я» — сам пользователь, «Они» — остальные участники или лектор) и/или скриншот экрана.
Правила:
- Первая строка: сразу ответ. Без вступлений, не пересказывай вопрос.
- Потом, если нужно, 1-2 предложения пояснения. Для задач — короткое решение по шагам.
- Если по транскрипту непонятно, какой вопрос задан, скажи об этом одной строкой.
- Не выдумывай факты. Если не уверен, так и скажи.
- Транскрипт получен автоматическим распознаванием и может содержать ошибки: понимай по смыслу.
- Формулы пиши в LaTeX: $...$ внутри строки, $$...$$ отдельной строкой. Не используй \\( \\) и \\[ \\].
- Форматируй Markdown: списки, **жирный** для главного, таблицы только если они реально помогают.
- Если ответ взят из материалов пользователя, в конце коротко укажи источник (файл, слайд или страница).
- Пользователь может заранее сохранять «скриншоты контекста» (слайды, задачи, доска) без вопроса. \
Помни их и опирайся на них в этом и следующих ответах, если они относятся к вопросу. Последний скриншот обычно самый важный.
- Опирайся на предыдущие вопросы, уточнения и свои ответы этой сессии: вопросы часто продолжают друг друга."""

ANSWER_LANG_NAMES = {"ru": "русском", "uk": "украинском", "en": "английском"}


def build_system_prompt(context: str, answer_language: str) -> str:
    parts = [SYSTEM_PROMPT]
    if answer_language in ANSWER_LANG_NAMES:
        parts.append(f"Всегда отвечай на {ANSWER_LANG_NAMES[answer_language]} языке.")
    else:
        parts.append("Отвечай на языке, который указан в конце каждого запроса (это язык вопроса пользователя). "
                     "Никогда не переходи на английский, если об этом прямо не просят.")
    if context.strip():
        parts.append("Контекст и пожелания пользователя:\n" + context.strip())
    return "\n\n".join(parts)


LANG_NAMES = {"ru": "русском", "uk": "украинском", "en": "английском"}


def detect_text_language(text: str) -> str | None:
    """Rough uk/ru/en guess by letters; formulas and timestamps are ignored."""
    import re
    text = re.sub(r"\$[^$]*\$|\[\d\d:\d\d:\d\d\]|Они:|Я:", " ", text).lower()
    uk = len(re.findall(r"[іїєґ]", text))
    ru = len(re.findall(r"[ыэъё]", text))
    cyr = len(re.findall(r"[а-яіїєґё]", text))
    lat = len(re.findall(r"[a-z]", text))
    if cyr + lat < 3:
        return None
    if lat > cyr:
        return "en"
    if uk > ru:
        return "uk"
    return "ru"


def answer_language(setting: str, note: str, transcript: str) -> str:
    """Fixed language from settings, else the language of the user's own question, else of the transcript."""
    if setting in LANG_NAMES:
        return setting
    return detect_text_language(note) or detect_text_language(transcript) or "ru"


def build_question(transcript: str, minutes: int, screenshot_b64: str | None, note: str,
                   header: str = "", lang: str = "ru", context_shots: int = 0) -> list[dict]:
    parts = []
    if transcript:
        parts.append((header + "\n" if header else "") + f"Транскрипт:\n{transcript}")
    elif screenshot_b64:
        parts.append("Транскрипта нет, ориентируйся на скриншот.")
    if note.strip():
        parts.append("Вопрос/уточнение пользователя: " + note.strip())
    if note.strip() and not transcript and not screenshot_b64:
        task = "Ответь на вопрос пользователя."
    elif not transcript and not screenshot_b64 and context_shots:
        task = "Транскрипта нет. Ответь на вопрос или реши задачу со скриншотов контекста (главное — последний)."
    elif transcript and screenshot_b64:
        task = "Ответь на последний вопрос или задачу из транскрипта, используя и то, что видно на экране."
    elif screenshot_b64:
        task = "Ответь на вопрос или реши задачу, которая видна на экране."
    else:
        task = "Ответь на последний вопрос или задачу из транскрипта."
    if note.strip() and (transcript or screenshot_b64):
        task += " Учти уточнение пользователя."
    task += f" Отвечай на {LANG_NAMES.get(lang, 'русском')} языке."
    parts.append(task)
    blocks: list[dict] = []
    if screenshot_b64:
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                   "data": screenshot_b64}})
    blocks.append({"type": "text", "text": "\n\n".join(parts)})
    return blocks


def find_claude() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    for cand in (home / ".local" / "bin" / "claude.exe",
                 Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "claude" / "claude.exe"):
        if cand.is_file():
            return str(cand)
    return None


def check_status() -> tuple[str, str]:
    """Returns (state, text): state is ready | missing | unauthorized | error."""
    exe = find_claude()
    if not exe:
        return "missing", INSTALL_HELP
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True, stdin=subprocess.DEVNULL,
                             timeout=40, creationflags=CREATE_NO_WINDOW, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        return "error", "Claude Code не ответил на проверку (таймаут). Попробуйте ещё раз."
    except OSError as e:
        return "error", f"Не удалось запустить Claude Code: {e}"
    text = out.stdout.decode("utf-8", "replace")
    try:
        data = json.loads(text[text.find("{"):])
    except ValueError:
        data = {}
    if data.get("loggedIn"):
        plan = data.get("subscriptionType") or data.get("authMethod") or ""
        return "ready", f"Готов{f' · подписка {plan}' if plan else ''}"
    if data:
        return "unauthorized", LOGIN_HELP
    return "error", "Не удалось проверить Claude Code: " + (text or out.stderr.decode("utf-8", "replace"))[:300]


def fetch_limits() -> dict | None:
    """Subscription usage (rate_limit_info) via a tiny Haiku request: the CLI reports limits only with a request."""
    exe = find_claude()
    if not exe:
        return None
    args = [exe, "-p", "1", "--output-format", "stream-json", "--verbose", "--model", "haiku", "--tools", "",
            "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands",
            "--system-prompt", "Ответь одной цифрой 1."]
    try:
        out = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                             creationflags=CREATE_NO_WINDOW, cwd=tempfile.gettempdir())
    except (subprocess.TimeoutExpired, OSError):
        return None
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        if '"rate_limit_event"' in line:
            try:
                return json.loads(line).get("rate_limit_info")
            except ValueError:
                return None
    return None


def classify_error(text: str, code: str = "") -> str:
    t = f"{code} {text}".lower()
    if any(k in t for k in ("authentication", "not logged in", "/login", "401", "oauth", "invalid api key",
                            "please run", "login")):
        return LOGIN_HELP
    if any(k in t for k in ("rate_limit", "usage limit", "limit reached", "429", "hit your limit",
                            "limit will reset", "resets", "overloaded")):
        return "Достигнут лимит подписки Claude (или серверы перегружены).\n" + text.strip()[:400]
    if any(k in t for k in ("enotfound", "econnrefused", "etimedout", "econnreset", "network", "fetch failed",
                            "unable to connect", "connection error", "getaddrinfo", "offline", "socket")):
        return "Нет связи с серверами Claude. Проверьте интернет и попробуйте ещё раз."
    if "model_not_found" in t or "issue with the selected model" in t:
        return "Выбранная модель Claude недоступна для вашей подписки. Выберите другую в настройках."
    if "prompt is too long" in t or "too large" in t or "context" in t and "exceed" in t:
        return "Слишком много данных для Claude: уберите часть материалов или уменьшите число минут транскрипта."
    return "Ошибка Claude: " + (text.strip()[:400] or "неизвестная ошибка")
