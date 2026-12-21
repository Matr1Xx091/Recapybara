"""Live "smart formulas": transcript phrases with spoken math are rewritten into LaTeX by Claude (Sonnet, low effort:
on a real lecture it was both more faithful and faster than Haiku) in the background,
e.g. «икс в квадрате плюс два икс» -> «$x^2 + 2x$»."""
import re
import time

from PySide6.QtCore import QObject, QTimer, Signal

from recapybara.claude.session import READY, ClaudeSession

MATH_RE = re.compile(
    r"(\b[xyzн]\b|икс|игрек|ігрек|\bзет\b|квадрат|\bкуб|степен|корн|корен|корін|дроб|интеграл|інтеграл|integral|"
    r"производн|похідн|дифференц|диференц|синус|косинус|тангенс|\bsin|\bcos|\btg\b|\btan\b|\bln\b|\blog|логарифм|"
    r"предел|лимит|границ[яію]|сумм[аеуы]|\bсума|равн[оаяы]\b|дорівн|плюс|минус|мінус|умнож|помнож|делён|делен|"
    r"поделить|поділ|матриц|вектор|определител|визначник|дельта|альфа|бета|гамма|лямбда|сигма|омега|\bпи\b|\bpi\b|"
    r"бесконечн|нескінчен|функци|уравнен|рівнян|неравенств|нерівн|процент|модул[ья] |факториал|"
    r"squared|cubed|derivative|square root|equals|\bplus\b|\bminus\b|\btimes\b|divided|fraction|\blimit\b|"
    r"[=+^²³√∫∑Σπ±×÷≤≥≠∞ᵢⱼ₀₁₂]|\d\s*[a-zA-Zхуа-я]\b|\d+\s*/\s*\d+|\bpᵢ|[a-z]\(\w\))",
    re.IGNORECASE)

SYSTEM = """Ты форматируешь живой транскрипт лекции (автоматическое распознавание речи, украинский, русский, английский).
Вход: строки «N| текст». Строки с пометкой «контекст:» — только для понимания, их не возвращай.
Для строки N с проговорённой математикой верни «N| текст», где математика записана в LaTeX внутри $...$.
Строки, которые менять не нужно (нет математики и ошибок распознавания), НЕ возвращай вовсе.
Если менять нечего ни в одной строке, ответь одним символом «-».

ГЛАВНОЕ ПРАВИЛО — ТОЧНОСТЬ. Это стенограмма, а не решение задачи:
- Записывай ровно то, что сказано в этой строке. Не добавляй переменных, множителей, членов и знаков,
  которых в строке нет, даже если по математике «должно быть иначе» или так было в контексте.
- Не удаляй и не пересказывай слова. Никаких многоточий, сокращений и пояснений.
- Если сказано неполное выражение («плюс», «мінус три ікс»), так и оставь его неполным.
- Если не уверен, что слово — математика, оставь его как есть.

Как звучат буквы: ікс/икс — x; ігрек/игрек — y; зет — z; ві/ве/ви/вэ — v; у (функция, «функція У», «дельта у») — u;
і/и как мнимая единица (особенно рядом с «у квадраті = −1», «плюс і») — i; дельта — \\partial или \\Delta по смыслу
(«дельта v за дельта x» — частная производная $\\frac{\\partial v}{\\partial x}$); пі — \\pi.
Примеры:
«икс в квадрате плюс два икс минус три равно нулю» -> «$x^2 + 2x - 3 = 0$»
«интеграл от нуля до единицы от икс в кубе дэ икс равен одной четвёртой» -> «$\\int_0^1 x^3\\,dx = \\frac14$»
«минус сумма пэ итое на логарифм по основанию два от пэ итое» -> «$-\\sum p_i \\log_2 p_i$»
«корень из а квадрат плюс бэ квадрат» -> «$\\sqrt{a^2 + b^2}$», «the square root of 16 is 4» -> «$\\sqrt{16} = 4$»
«Плюс.» -> (не возвращать)   «Дельта ви.» -> «$\\partial v$.»   «Мінус три ікс» -> «$-3x$»
Словесные связки вида «равно», «делённое на», «корень из», «в степени» входят в формулу целиком.
Обычные слова вокруг формул не перефразируй и не добавляй пояснений. Исправляй только явно
неверно распознанные слова и термины по смыслу (так, как их на самом деле сказал лектор) («налого рифм» -> «на логарифм», «Integral» -> «интеграл»,
«Производное sin x равна» -> «Производная $\\sin x$ равна»).

СКЛЕЙКА. Лектор часто делает паузу посреди формулы, и она разрывается на две строки.
Перед новыми строками может идти «пред P| текст» — предыдущая реплика того же человека (уже оформленная).
Если новая строка N продолжает формулу или фразу из строки выше (P или предыдущей строки пакета), верни
«P| объединённый текст» (вся строка P + продолжение, формула собрана в одну $...$) и «N| ^».
Если продолжение только уточняет P, можешь вернуть исправленную P и отдельно N. Если связи нет — P не возвращай.
Пример:
пред 7| Похідна дорівнює $2x$
8| плюс три, помножене на синус ікс.
Ответ:
7| Похідна дорівнює $2x + 3\\sin x$.
8| ^
Отвечай только строками «N| ...», без кода и комментариев."""

BATCH_MAX = 6
CONTEXT_LINES = 2
RESET_CONTEXT = 3500  # tokens of one turn (instructions ≈2000 + dialog so far)
MERGE = "^"


# Signs of an actual formula: variables, spoken operators, functions, symbols, numbers next to letters.
# Terms alone («функція», «похідна», «сума», «процент», «границя») are ordinary lecture words: formatting them
# would cost a Claude request and change nothing, so they count only together with a formula sign.
FORMULA_RE = re.compile(
    r"(\b[xyz]\b|икс|ікс|игрек|ігрек|\bзет\b|квадрат|\bв кубі?\b|\bкуб[еі]\b|степен|степін|корн[ея]|корень|корін|"
    r"дроб|интеграл|інтеграл|integral|синус|косинус|тангенс|котангенс|\bsin|\bcos|\btg\b|\btan\b|\bln\b|\blog|"
    r"логарифм|равн[оаяы]\b|дорівн|\bплюс\b|\bминус\b|\bмінус\b|умнож|помнож|делён|делен|поделить|поділ|"
    r"дельта|альфа|бета|гамма|лямбда|сигма|омега|епсилон|эпсилон|\bпи\b|\bпі\b|\bpi\b|бесконечн|нескінчен|"
    r"факториал|факторіал|squared|cubed|square root|equals|\bplus\b|\bminus\b|\btimes\b|divided|"
    r"[=+^²³√∫∑Σπ±×÷≤≥≠∞ᵢⱼ₀₁₂]|\d\s*[a-zA-Zхуа-я]\b|\d+\s*/\s*\d+|[a-z]\(\w\))",
    re.IGNORECASE)


def has_math(text: str) -> bool:
    return bool(FORMULA_RE.search(text))


_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ']{4,}")
# spoken numbers and words that legitimately become symbols: «нуля» -> 0, «восьми» -> 8, «прямує» -> \to
NUMBER_WORD_RE = re.compile(
    r"^(нул|один|одн|двох|двух|двадц|двест|двіст|трьох|трёх|трид|трист|четыр|чотир|сорок|пят|п'ят|шест|шіст|"
    r"сем|сім|вос|вісім|восьм|девя|дев'я|десят|сот|сто|тисяч|тысяч|половин|третин|четверт|прямує|прямуют|"
    r"стремит|основ|ступ|разу|рази|раз|итое|итая|итый|ітий|ітого|индекс|індекс)", re.IGNORECASE)


def is_faithful(src: str, out: str) -> bool:
    """Rejects rewrites that drop the speaker's words or invent text."""
    if out.count("$") % 2 or len(out) > 3 * len(src) + 40:
        return False
    if ("..." in out or "…" in out) and not ("..." in src or "…" in src):
        return False
    prose = re.sub(r"\$[^$]*\$", " ", out).lower()
    # invented prose: words in the answer (outside formulas) that the speaker did not say
    src_l = src.lower()
    added = [w for w in _WORD_RE.findall(prose) if w[:3] not in src_l]
    if len(added) > max(1, len(_WORD_RE.findall(src)) // 4):
        return False
    words = [w.lower() for w in _WORD_RE.findall(src) if not MATH_RE.fullmatch(w)]
    if not words:
        return True
    kept = sum(1 for w in words if w[:3] in prose)
    # math words legitimately turn into LaTeX, misheard words get fixed; most of the sentence must survive
    math_words = sum(1 for w in words if w[:3] not in prose and (MATH_RE.search(w) or NUMBER_WORD_RE.match(w)))
    return kept + math_words >= 0.65 * len(words)


class MathFormatter(QObject):
    formatted = Signal(int, str)
    merged = Signal(int, int)  # uid, merged into uid
    problem = Signal(str)
    usage = Signal(str, dict)       # forwarded from whichever assistant formats now
    limits = Signal(dict)
    gemini_event = Signal(object)

    def __init__(self, parent=None, model: str = "sonnet", provider: str = "claude", api_key: str = ""):
        super().__init__(parent)
        self.claude = None
        self.enabled = False
        self.set_provider(provider, model, api_key)
        # uid, raw text, older context lines
        self._pending: list[tuple[int, str, list[str]]] = []
        # uid -> (uid, raw, shown) of the previous live phrase of the same speaker; asked at send time,
        # so merges from the previous batch are already applied
        self.prev_provider = lambda uid: None
        self._inflight: dict[int, str] = {}
        self._order: list[int] = []
        self._backoff_until = 0.0
        self._warned = False
        self._timer = QTimer(self, singleShot=True, interval=350)
        self._timer.timeout.connect(self._pump)

    def set_provider(self, provider: str, model: str, api_key: str = "") -> None:
        """Claude (Sonnet via Claude Code), Gemini (a flash-lite model) or ChatGPT (Luna via Codex): can change during
        a session."""
        old = self.claude
        if old is not None and old.provider == provider and old.model == model and \
                (provider != "gemini" or old.api_key == api_key):
            return
        if old is not None:
            old.shutdown()
            old.deleteLater()
        if provider == "gemini":
            from recapybara.claude.gemini import GeminiSession
            session = GeminiSession(self)
            session.gemini_event.connect(self.gemini_event)
        elif provider == "chatgpt":
            from recapybara.claude.chatgpt import ChatGPTSession
            session = ChatGPTSession(self)
        else:
            session = ClaudeSession(self)
        session.configure(model, "low", SYSTEM, [], 0, api_key=api_key)
        # the formatter needs no memory (context comes with every batch), but each batch re-reads the whole dialog:
        # a new dialog every ~10 batches is cheaper than a long one (and than a new process per batch)
        session.reset_at = RESET_CONTEXT
        session.done.connect(self._on_done)
        session.failed.connect(self._on_failed)
        session.state_changed.connect(lambda st, d: self._pump() if st == READY else None)
        session.usage.connect(self.usage)
        session.limits.connect(self.limits)
        self.claude = session
        if old is not None:
            self._inflight.clear()
            self._order = []
            self._warned = False
            self._backoff_until = 0.0
            if self.enabled:
                session.start()
                self._timer.start()

    def start(self) -> None:
        self.enabled = True
        self.claude.start()

    def stop(self) -> None:
        self.enabled = False
        self._pending.clear()
        self._inflight.clear()
        self.claude.shutdown()

    def reset(self) -> None:
        self._pending.clear()
        self._inflight.clear()
        self._order = []
        if self.enabled:
            self.claude.restart()

    def submit(self, uid: int, text: str, context: list[str]) -> None:
        if not self.enabled or not has_math(text):
            return
        self._pending.append((uid, text, context[-CONTEXT_LINES:]))
        self._timer.start()

    def _pump(self) -> None:
        if not self.enabled or self._inflight or not self._pending or self.claude.state != READY:
            return
        if time.monotonic() < self._backoff_until:
            self._timer.start(int((self._backoff_until - time.monotonic()) * 1000) + 50)
            return
        batch, self._pending = self._pending[:BATCH_MAX], self._pending[BATCH_MAX:]
        ids = {uid for uid, *_ in batch}
        prevs = {uid: self.prev_provider(uid) for uid, *_ in batch}
        lines, self._order = [], []
        first_prev = prevs[batch[0][0]]
        for c in batch[0][2]:
            if c not in (t for _, t, *_ in batch) and not (first_prev and c in first_prev[1:]):
                lines.append(f"контекст: {c}")
        for uid, text, _ctx in batch:
            prev = prevs[uid]
            if prev and prev[0] not in ids and prev[0] not in self._inflight:
                lines.append(f"пред {prev[0]}| {prev[2]}")
                self._inflight[prev[0]] = prev[1]
                self._order.append(prev[0])
            lines.append(f"{uid}| {text}")
            self._inflight[uid] = text
            self._order.append(uid)
        self.claude.ask([{"type": "text", "text": "\n".join(lines)}])

    def _on_done(self, answer: str, _sec: float) -> None:
        results: dict[int, str] = {}
        for line in answer.splitlines():
            m = re.match(r"\s*(?:пред\s*)?(\d+)\s*\|\s?(.*)$", line)
            if m and int(m.group(1)) in self._inflight:
                results[int(m.group(1))] = m.group(2).strip()
        merged_into: dict[int, int] = {}
        for uid, text in results.items():
            if text == MERGE and uid in self._order and self._order.index(uid) > 0:
                target = self._order[self._order.index(uid) - 1]
                while target in merged_into:
                    target = merged_into[target]
                merged_into[uid] = target
        raw = dict(self._inflight)
        for uid, target in merged_into.items():
            raw[target] = raw[target] + " " + raw[uid]
        emitted = set()
        for uid in self._order:
            text = results.get(uid)
            if not text or text == MERGE or text == self._inflight[uid]:
                continue
            if is_faithful(raw[uid], text):
                self.formatted.emit(uid, text)
                emitted.add(uid)
        # a phrase disappears into the previous one only if that line really received the combined text
        for uid, target in merged_into.items():
            if target in emitted:
                self.merged.emit(uid, target)
        self._inflight.clear()
        self._order = []
        self._pump()

    def _on_failed(self, msg: str) -> None:
        self._inflight.clear()
        self._backoff_until = time.monotonic() + 30
        if not self._warned:
            self._warned = True
            self.problem.emit("Формулы в транскрипте временно недоступны: " + msg.splitlines()[0])
        self._timer.start(30_000)
