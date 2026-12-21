"""Speech recognition: Groq cloud Whisper (free tier) and/or local faster-whisper, with automatic fallback.

Modes: "auto"  - Groq first; when its limit runs out (or the network fails) the PC takes over until Groq is back,
         "groq"  - cloud only (waits out the limit),
         "local" - PC only.
Mode and models can be changed during a session. The PC model loads in the background: meanwhile Groq keeps
recognizing (if there is a key), so switching never leaves a gap.
"""
import collections
import os
import re
import threading
import time
from datetime import datetime

import numpy as np
from PySide6.QtCore import QThread, Signal

from recapybara.audio.groq_stt import GroqClient, GroqError
from recapybara.core.errlog import log_error
from recapybara.core.keys import key_id

HALLUCINATIONS = re.compile(
    r"(субтитр|dimatorzok|продолжение следует|спасибо за (просмотр|внимание)|дякую за перегляд|"
    r"thanks? (you )?for watching|подписывайтесь|like and subscribe|amara\.org|редактор субтитров|"
    r"^\W*$)",
    re.IGNORECASE,
)

MIN_AUDIO_SEC = 0.35
SHORT_SEC = 3.0
CONTEXT_CHARS = 180
DETECT_WINDOW_SEC = 20
GROQ_PROMPT_CHARS = 420      # Groq rejects prompts over 224 tokens; Cyrillic is about 2 chars per token
GROQ_SHORT_WAIT_SEC = 4      # a per-minute limit that resets this soon is waited out instead of switching to the PC
GROQ_NETWORK_PAUSE_SEC = 30  # after a network error the PC works this long before Groq is tried again
GROQ_MIN_BILLED_SEC = 10     # Groq bills every request as at least 10 s of audio

# Word glossaries (no symbols: formula-like prompts make Whisper paste formulas into unclear audio).
MATH_GLOSSARY = {
    "uk": "Лекція з вищої математики. Функція, похідна, частинна похідна, інтеграл, ікс, ігрек, дельта, "
          "границя, рівняння, комплексне число, у квадраті, у кубі, дорівнює.",
    "ru": "Лекция по высшей математике. Функция, производная, частная производная, интеграл, икс, игрек, дельта, "
          "предел, уравнение, комплексное число, в квадрате, в кубе, равно.",
    "en": "Math lecture. Function, derivative, partial derivative, integral, x, y, delta, limit, equation, "
          "complex number, squared, cubed, equals.",
}


class LanguageTracker:
    """Remembers the language of the talk: short or uncertain phrases follow it instead of a random guess."""

    def __init__(self):
        self.scores: dict[str, float] = {}

    def update(self, lang: str, prob: float, seconds: float) -> None:
        if seconds < 2.0 or prob < 0.6:
            return
        for k in self.scores:
            self.scores[k] *= 0.85
        self.scores[lang] = self.scores.get(lang, 0.0) + prob * min(seconds, 10.0)

    def dominant(self) -> str | None:
        if not self.scores:
            return None
        lang, score = max(self.scores.items(), key=lambda kv: kv[1])
        return lang if score >= 3.0 else None


_REPEAT_RE = re.compile(r"(\b.{1,60}?)(?:[\s,.;:!?-]+\1\b){2,}", re.IGNORECASE | re.DOTALL)


def collapse_repeats(text: str) -> str:
    """'равно равно равно равно' -> 'равно', 'и так далее и так далее и так далее' -> 'и так далее'."""
    prev = None
    while prev != text:
        prev = text
        text = _REPEAT_RE.sub(r"\1", text)
    return text


def _echoes_prompt(text: str, prompt: str) -> bool:
    """Whisper sometimes repeats its prompt on noise or silence."""
    t = text.strip(" .,!?…").lower()
    return len(t) >= 12 and t in prompt.lower()


def _short_error(e: Exception) -> str:
    text = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    return text[:160]


def _is_gpu_error(e: Exception) -> bool:
    t = str(e).lower()
    return any(k in t for k in ("cuda", "cublas", "cudnn", "out of memory", "gpu", "dll"))


def _looks_like_download_error(e: Exception) -> bool:
    t = f"{type(e).__name__} {e}".lower()
    return any(k in t for k in ("connection", "resolve", "huggingface", "localentrynotfound", "timeout", "snapshot"))


def _clock(ts: float) -> str:
    when = datetime.fromtimestamp(ts)
    return f"{when:%H:%M}" if when.date() == datetime.now().date() else f"{when:%d.%m %H:%M}"


class _Stopped(Exception):
    """The engine was stopped or cannot continue."""


class SttEngine(QThread):
    status = Signal(str)              # busy state: loading, waiting for the limit
    ready = Signal(str)               # what recognizes now
    warning = Signal(str)
    failed = Signal(str)
    result = Signal(str, int, str, bool, str, float)  # source, seg_id, text, is_final, language, started_at
    cloud = Signal(bool)              # phrases go to Groq now (the segmenter cuts them shorter)
    groq_event = Signal(object)       # dict: request spending / limit / key problems, for the usage card
    groq_key_switched = Signal(int, str)  # another Groq key took over by itself: index, reason (limit | auth)

    def __init__(self, model_name: str, languages: list[str], math: bool = False, mode: str = "local",
                 groq_key: str = "", groq_model: str = "whisper-large-v3", parent=None):
        super().__init__(parent)
        self.model_name = model_name      # wanted PC model
        self.languages = list(languages)
        self.math = math
        self.terms = ""
        self.mode = mode
        self.groq_key = groq_key.strip()
        self.groq_keys: list[tuple[str, str]] = []   # [(name, key)] when there are several
        self.groq_auto = True
        self._key_blocked: dict[str, float] = {}     # key id -> until (limit hit or rejected)
        self.groq_model = groq_model
        self.tracker = LanguageTracker()
        self._context: dict[str, collections.deque] = {}
        self._recent_audio: dict[str, collections.deque] = {}
        self.last_metrics = (0.0, 0.0)
        self.model = None
        self.loaded_name = ""             # PC model that is loaded (may differ from model_name while switching)
        self.device = ""
        self._loading = ""                # name being loaded in the background
        self._failed_name = ""            # this PC model could not be loaded: do not retry it in a loop
        self._groq: GroqClient | None = None
        self._groq_paused_until = 0.0
        self._groq_off = False            # the key was rejected
        self._label = ""
        self._cloud = None
        self._cond = threading.Condition()
        self._finals: collections.deque = collections.deque()
        self._partials: dict[str, tuple[int, np.ndarray, float]] = {}
        self._last_final: dict[str, int] = {}
        self._stop = False
        self._dead = False
        # «Gemini Live» mode: this engine is only the fallback (Groq, then the PC) while Gemini is paused; the PC
        # model is not loaded in advance then (it loads only if Gemini and Groq both fail)
        self.standby = False
        self.groq_allowed = True  # Groq is switched off in the recognition order: not even as a bridge

    # ---------- control from the UI thread ----------
    def set_languages(self, languages: list[str]) -> None:
        self.languages = list(languages)

    def set_groq(self, mode: str, key: str, model: str) -> None:
        with self._cond:
            key = key.strip()
            if key != self.groq_key or model != self.groq_model:
                self._groq = None
                self._groq_off = False
            if key != self.groq_key:  # another key: its own limit state, not the previous key's pause
                self._groq_paused_until = self._key_blocked.get(key_id(key), 0.0)
            self.mode, self.groq_key, self.groq_model = mode, key, model
            self._cond.notify_all()
        if self.isRunning():
            if mode != "groq" and not self.standby:
                self._ensure_loading()
            self._refresh_label()

    def set_groq_keys(self, keys: list, active: int, auto: bool) -> None:
        """Several Groq keys ([name, key]); auto: a key that hits a limit (or is rejected) hands over to the next."""
        with self._cond:
            self.groq_keys = [(str(n), str(k).strip()) for n, k in keys if str(k).strip()]
            self.groq_auto = auto
            if self.groq_keys:
                key = self.groq_keys[min(max(0, active), len(self.groq_keys) - 1)][1]
                if key != self.groq_key:
                    self.groq_key = key
                    self._groq = None
                    self._groq_off = False
                    self._groq_paused_until = self._key_blocked.get(key_id(key), 0.0)
            self._cond.notify_all()
        if self.isRunning():
            self._refresh_label()

    def _next_key(self) -> int | None:
        """Index of another key that is not blocked right now (None: none, or auto switching is off)."""
        if not self.groq_auto or len(self.groq_keys) < 2:
            return None
        now = time.time()
        cur = next((i for i, (_n, k) in enumerate(self.groq_keys) if k == self.groq_key), -1)
        order = list(range(cur + 1, len(self.groq_keys))) + list(range(0, max(cur, 0)))
        return next((i for i in order if self._key_blocked.get(key_id(self.groq_keys[i][1]), 0) <= now), None)

    def _switch_key(self, index: int, reason: str) -> None:
        self.groq_key = self.groq_keys[index][1]
        self._groq = None
        self._groq_off = False
        self._groq_paused_until = 0.0
        self.groq_key_switched.emit(index, reason)

    def restart_groq(self) -> None:
        """«Перезапустить Groq»: a fresh connection, no pause after the last error, the key is tried again."""
        with self._cond:
            self._groq = None
            self._groq_off = False
            self._groq_paused_until = 0.0
            self._cond.notify_all()
        if self.isRunning():
            self._refresh_label()

    def set_local_model(self, name: str) -> None:
        with self._cond:
            if name == self.model_name:
                return
            self.model_name = name
            self._failed_name = ""
        if self.isRunning() and self.mode != "groq" and not self.standby:
            self._ensure_loading()
            self._refresh_label()

    def reset_context(self) -> None:
        with self._cond:
            self._partials.clear()
            self._context.clear()
            self._recent_audio.clear()
            self.tracker = LanguageTracker()

    def submit_partial(self, source: str, seg_id: int, audio: np.ndarray, started_at: float) -> None:
        with self._cond:
            if self._dead:
                return
            self._partials[source] = (seg_id, audio, started_at)
            self._cond.notify_all()

    def submit_final(self, source: str, seg_id: int, audio: np.ndarray | None, started_at: float) -> None:
        with self._cond:
            if self._dead:
                return
            self._finals.append((source, seg_id, audio, started_at))
            p = self._partials.get(source)
            if p and p[0] <= seg_id:
                del self._partials[source]
            self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self.wait(10000)

    # ---------- thread ----------
    def run(self) -> None:
        try:
            if self._prepare():
                self._loop()
        except _Stopped:
            pass
        finally:
            with self._cond:
                self._dead = True
                self._finals.clear()
                self._partials.clear()
            self.model = None

    def _prepare(self) -> bool:
        if self.mode == "groq" and not self.groq_key:
            self.failed.emit("Распознавание включено только через Groq, но ключ Groq не указан. Добавьте ключ в "
                             "настройках (бесплатно: console.groq.com/keys) или включите другой способ.")
            return False
        if self.mode == "auto" and not self.groq_key and not self.standby:
            self.warning.emit("Ключ Groq не указан, распознаёт ПК. Бесплатный ключ можно получить на "
                              "console.groq.com/keys")
        if self.mode != "groq" and not self.standby:
            self._ensure_loading()  # in "auto" too: the PC is ready the moment the Groq limit runs out
        self._refresh_label()
        return True

    def _sleep(self, seconds: float, until=None) -> None:
        """Waits, waking up early on stop (or when until() becomes true)."""
        with self._cond:
            self._cond.wait_for(lambda: self._stop or (until is not None and until()), timeout=max(0.0, seconds))
            if self._stop:
                raise _Stopped

    def _groq_usable(self) -> bool:
        return self.groq_allowed and bool(self.groq_key) and not self._groq_off \
            and time.time() >= self._groq_paused_until

    def _route(self) -> str:
        """groq | local | wait (cloud-only mode during a Groq pause)."""
        if self.mode == "groq":
            return "groq" if self._groq_usable() else "wait"
        if self.mode == "auto":
            return "groq" if self._groq_usable() else "local"
        if self.model is None and self._groq_usable():
            return "groq"  # PC-only mode, but its model is still loading: Groq bridges the gap
        return "local"

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._stop and not self._finals and not self._partials:
                    self._cond.wait()
                if self._stop:
                    break
                if self._finals:
                    source, seg_id, audio, started_at = self._finals.popleft()
                    final = True
                    self._last_final[source] = max(seg_id, self._last_final.get(source, 0))
                else:
                    source, (seg_id, audio, started_at) = self._partials.popitem()
                    final = False
                    if seg_id <= self._last_final.get(source, 0):
                        continue
                    if self._route() != "local" or self.model is None:
                        continue  # drafts would burn the Groq request limit: only whole phrases go there
            text, lang = "", ""
            if audio is not None and len(audio) >= MIN_AUDIO_SEC * 16000:
                text, lang = self._recognize(audio, final, source)
            if final or text:
                self.result.emit(source, seg_id, text, final, lang, started_at)

    # ---------- status line ----------
    def _refresh_label(self) -> None:
        route = self._route()
        if self._cloud != (route == "groq"):
            self._cloud = route == "groq"
            self.cloud.emit(self._cloud)
        busy = False
        if route == "groq":
            label = f"Groq · {self.groq_model.removeprefix('whisper-')}"
            if self._loading:
                label += f" · ПК загружает {self._loading}"
        elif route == "wait":
            label, busy = f"Лимит Groq исчерпан, жду до {_clock(self._groq_paused_until)}", True
        elif self.model is not None:
            label = f"ПК · {self.loaded_name} · {'GPU' if self.device == 'cuda' else 'CPU'}"
            if self._loading:
                label += f" · загружаю {self._loading}"
            elif self.mode == "auto" and self.groq_key and not self._groq_off \
                    and self._groq_paused_until - time.time() > 5:
                label += f" (Groq с {_clock(self._groq_paused_until)})"
        elif self._loading:
            label, busy = f"Загрузка модели Whisper «{self._loading}»… (первый раз она скачивается)", True
        else:
            label = "Распознавание недоступно"
        if label != self._label:
            self._label = label
            (self.status if busy else self.ready).emit(label)

    # ---------- routing ----------
    def _recognize(self, audio: np.ndarray, final: bool, source: str) -> tuple[str, str]:
        try:
            while True:
                route = self._route()
                if route == "groq":
                    try:
                        return self._via_groq(audio, source)
                    except GroqError as e:
                        if not self._on_groq_error(e):
                            return "", ""
                        continue
                if route == "wait":
                    self._refresh_label()
                    self._sleep(self._groq_paused_until - time.time(), until=lambda: self.mode != "groq")
                    continue
                return self._via_local(audio, final, source)
        finally:
            self._refresh_label()

    def _on_groq_error(self, e: GroqError) -> bool:
        """Returns True to route the phrase again (Groq, or the PC if Groq got paused), False to drop it."""
        now = time.time()
        fallback = self.mode != "groq"
        kid = key_id(self.groq_key)
        if e.kind in ("auth", "limit"):
            until = now + (86400 if e.kind == "auth" else max(e.retry_after, 1.0))
            self._key_blocked[kid] = until
            self.groq_event.emit({"kind": e.kind, "message": str(e), "until": until, "key": kid})
            nxt = self._next_key()
            if nxt is not None:  # another key takes over: the same phrase goes to it right away
                self._switch_key(nxt, e.kind)
                return True
            if self.groq_auto and len(self.groq_keys) > 1:
                # every key is out: wait for the one whose limit ends first (a rejected key is blocked for a day)
                wait = [(self._key_blocked.get(key_id(k), now), i) for i, (_n, k) in enumerate(self.groq_keys)]
                until, best = min(wait)
                if until < now + 86000:
                    if self.groq_keys[best][1] != self.groq_key:
                        self._switch_key(best, "wait")
                    self._groq_paused_until = until
                    if fallback:
                        self.warning.emit(f"Лимит Groq закончился у всех ключей. До {_clock(until)} "
                                          "распознаёт ПК, потом снова Groq.")
                    return True
        if e.kind == "auth":
            self._groq_off = True
            if not fallback:
                self.failed.emit(f"{e} Проверьте ключ в настройках.")
                raise _Stopped
            self.warning.emit(f"{e}. Распознаёт ПК, проверьте ключ в настройках.")
            return True
        if e.kind == "limit":
            self._groq_paused_until = now + max(e.retry_after, 1.0)
            if fallback:
                self.warning.emit(f"Бесплатный лимит Groq закончился. До {_clock(self._groq_paused_until)} "
                                  "распознаёт ПК, потом снова Groq.")
            return True
        if e.kind == "network" and fallback:
            if self._label.startswith("Groq"):
                self.warning.emit(f"{e}. Пока распознаёт ПК.")
            self._groq_paused_until = now + GROQ_NETWORK_PAUSE_SEC
            return True
        self.warning.emit(str(e))
        if fallback:  # this one phrase goes to the PC, the next tries Groq again
            self._groq_paused_until = now + 0.5
            return True
        return False

    # ---------- Groq ----------
    def _client(self) -> GroqClient:
        if self._groq is None:
            self._groq = GroqClient(self.groq_key, self.groq_model)
        return self._groq

    def _via_groq(self, audio: np.ndarray, source: str) -> tuple[str, str]:
        if self._key_blocked.get(key_id(self.groq_key), 0) > time.time():  # the current key is still out
            nxt = self._next_key()
            if nxt is not None:
                self._switch_key(nxt, "limit")
        use_prompt, attempt = True, 0
        while True:
            attempt += 1
            try:
                return self._transcribe_groq(audio, source, use_prompt)
            except GroqError as e:
                log_error(f"Groq: {e.kind}: {e}")
                if e.kind == "limit" and e.retry_after <= GROQ_SHORT_WAIT_SEC and attempt <= 3:
                    self._sleep(e.retry_after + 0.2)
                    continue
                if e.kind == "network" and attempt <= 2:  # a dropped connection or 5xx usually works a moment later
                    self._sleep(0.8 * attempt)
                    continue
                if e.kind == "bad_request" and use_prompt and "prompt" in str(e).lower():
                    use_prompt = False
                    continue
                raise

    def _groq_call(self, audio: np.ndarray, lang: str | None, prompt: str | None) -> dict:
        client = self._client()
        r = client.transcribe(audio, lang, prompt)
        seconds = len(audio) / 16000
        self.groq_event.emit({"kind": "ok", "audio": seconds, "billed": max(seconds, GROQ_MIN_BILLED_SEC),
                              "headers": dict(client.limits), "model": self.groq_model,
                              "key": key_id(client.api_key if hasattr(client, "api_key") else self.groq_key)})
        return r

    def _groq_language(self, seconds: float) -> str | None:
        langs = self.languages
        if len(langs) == 1:
            return langs[0]
        dominant = self.tracker.dominant()
        if dominant in langs and seconds < SHORT_SEC:
            return dominant
        return None  # let Groq detect it

    def _transcribe_groq(self, audio: np.ndarray, source: str, use_prompt: bool) -> tuple[str, str]:
        seconds = len(audio) / 16000
        lang = self._groq_language(seconds)
        prompt = self._prompt(source, lang, GROQ_PROMPT_CHARS) if use_prompt else None
        r = self._groq_call(audio, lang, prompt)
        detected, prob = lang, 0.0
        if lang is None:
            detected, prob = r.get("language_code") or "", 0.9
            if detected not in self.languages:  # a language that is not allowed: redo in the most likely one
                dominant = self.tracker.dominant()
                detected, prob = (dominant if dominant in self.languages else self.languages[0]), 0.0
                prompt = self._prompt(source, detected, GROQ_PROMPT_CHARS) if use_prompt else None
                r = self._groq_call(audio, detected, prompt)
        segs = r.get("segments") or [{"text": r.get("text", "")}]
        items = [(str(s.get("text", "")), float(s.get("avg_logprob", 0.0)), float(s.get("no_speech_prob", 0.0)))
                 for s in segs]
        text = self._filter(items, prompt, seconds)
        self._remember(source, audio, text, detected, prob, seconds)
        return text, detected

    # ---------- local faster-whisper ----------
    def _ensure_loading(self) -> None:
        """Starts loading the wanted PC model in the background (no-op if it is loaded or already loading)."""
        with self._cond:
            name = self.model_name
            if self._loading or self._stop or name == self._failed_name:
                return
            if self.model is not None and self.loaded_name == name:
                return
            self._loading = name
        threading.Thread(target=self._load_worker, args=(name,), daemon=True, name="whisper-load").start()

    def _load_worker(self, name: str) -> None:
        self._refresh_label()
        model, device = self._build_model(name)
        with self._cond:
            self._loading = ""
            if model is not None and not self._stop:
                self.model, self.loaded_name, self.device = model, name, device
            elif model is None:
                self._failed_name = name
            self._cond.notify_all()
        self._refresh_label()
        if model is not None and self.model_name != name and self.mode != "groq":
            self._ensure_loading()  # the choice changed while this one was loading

    def _build_model(self, name: str):
        """Loads a model on the GPU (CPU if that fails). Returns (model, device) or (None, "")."""
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        try:
            import ctranslate2
            from faster_whisper import WhisperModel
        except Exception as e:  # noqa: BLE001
            self._load_problem(f"Не удалось загрузить faster-whisper: {_short_error(e)}")
            return None, ""
        try:
            cuda_count = ctranslate2.get_cuda_device_count()
        except Exception:  # noqa: BLE001
            cuda_count = 0
        if cuda_count > 0:
            try:
                model = WhisperModel(name, device="cuda", compute_type="int8_float16")
                self._warmup(model)
                return model, "cuda"
            except Exception as e:  # noqa: BLE001
                if not _is_gpu_error(e) and _looks_like_download_error(e):
                    self._load_problem(self._download_message(e))
                    return None, ""
                reason = "не хватило видеопамяти" if "memory" in str(e).lower() else _short_error(e)
                self.warning.emit(f"GPU не подошёл для «{name}» ({reason}), распознавание на CPU")
        else:
            self.warning.emit("CUDA недоступна, распознавание на ПК пойдёт на процессоре (медленнее)")
        return self._build_cpu(name)

    def _build_cpu(self, name: str):
        from faster_whisper import WhisperModel
        try:
            model = WhisperModel(name, device="cpu", compute_type="int8",
                                 cpu_threads=max(2, (os.cpu_count() or 4) // 2))
            self._warmup(model)
            return model, "cpu"
        except Exception as e:  # noqa: BLE001
            self._load_problem(self._download_message(e) if _looks_like_download_error(e)
                               else f"Не удалось загрузить модель Whisper: {_short_error(e)}")
            return None, ""

    def _load_problem(self, text: str) -> None:
        # with Groq still working this is only a warning; without it recognition is down
        if self.mode != "local" and self._groq_usable() or (self.mode == "local" and self.model is not None):
            self.warning.emit(text)
        else:
            self.failed.emit(text)

    @staticmethod
    def _download_message(e: Exception) -> str:
        return ("Не удалось скачать модель Whisper. Для первого запуска нужен интернет "
                f"(модель скачивается один раз). Подробности: {_short_error(e)}")

    @staticmethod
    def _warmup(model) -> None:
        segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)
        list(segments)

    def _via_local(self, audio: np.ndarray, final: bool, source: str) -> tuple[str, str]:
        if self.model is None:
            self._ensure_loading()
            self._refresh_label()
            # wait for the background load; Groq coming back (auto mode) also ends the wait
            self._sleep(600, until=lambda: self.model is not None or not self._loading
                        or (self.mode != "local" and self._groq_usable()))
            if self.model is None:
                if self._groq_usable() and self.mode != "local":
                    return self._recognize(audio, final, source)
                return "", ""
        try:
            return self._transcribe(audio, final, source)
        except Exception as e:  # noqa: BLE001
            if _is_gpu_error(e) and self.device == "cuda":
                self.warning.emit(f"Ошибка GPU ({_short_error(e)}). Переключаюсь на CPU…")
                name = self.loaded_name
                self.model = None
                model, device = self._build_cpu(name)
                if model is not None:
                    self.model, self.device = model, device
            else:
                self.warning.emit(f"Ошибка распознавания: {_short_error(e)}")
            return "", ""

    # ---------- shared ----------
    def _prompt(self, source: str, lang: str | None, limit: int = 0) -> str | None:
        glossary = MATH_GLOSSARY.get(lang, "") if self.math else ""
        rest = []
        if self.terms.strip():
            rest.append(self.terms.strip()[:200])
        ctx = " ".join(self._context.get(source, []))[-CONTEXT_CHARS:]
        if ctx:
            rest.append(ctx[ctx.find(" ") + 1:] if len(ctx) == CONTEXT_CHARS else ctx)
        tail = " ".join(rest)
        if limit:
            if len(tail) > limit:
                tail = tail[-limit:]
                tail = tail[tail.find(" ") + 1:]
            room = limit - len(tail) - 1
            if len(glossary) > room:  # the glossary gives way to the terms and the recent context
                glossary = glossary[:max(0, room)].rsplit(" ", 1)[0] if room > 40 else ""
        return " ".join(p for p in (glossary, tail) if p) or None

    def _pick_language(self, model, audio: np.ndarray, seconds: float, source: str) -> tuple[str | None, float]:
        langs = self.languages
        if len(langs) == 1:
            return langs[0], 1.0
        dominant = self.tracker.dominant()
        if dominant in langs and seconds < SHORT_SEC:
            return dominant, 0.0
        # detect on the recent speech of the same speaker + this phrase: one fragment is often too short
        recent = list(self._recent_audio.get(source, []))
        det = np.concatenate(recent + [audio])[-16000 * DETECT_WINDOW_SEC:] if recent else audio
        lang, prob, all_probs = model.detect_language(det)
        probs = dict(all_probs or [])
        if lang not in langs:
            lang = max(langs, key=lambda l: probs.get(l, 0.0))
            prob = probs.get(lang, 0.0)
        if dominant in langs and lang != dominant and prob < 0.75:
            return dominant, 0.0
        return lang, prob

    def _filter(self, items: list[tuple[str, float, float]], prompt: str | None, seconds: float) -> str:
        """items: (text, avg_logprob, no_speech_prob) per segment. Drops silence, loops and invented words."""
        parts, logprobs, nospeech = [], [], []
        for raw, logprob, ns in items:
            if ns > 0.6 and logprob < -1.0:
                continue
            t = collapse_repeats(raw.strip())
            if t and not HALLUCINATIONS.search(t) and not (prompt and _echoes_prompt(t, prompt)):
                parts.append(t)
                logprobs.append(logprob)
                nospeech.append(ns)
        text = collapse_repeats(" ".join(parts).strip())
        self.last_metrics = (min(logprobs, default=0.0), max(nospeech, default=0.0))
        # short fragments decoded with low confidence are almost always invented words
        if text and seconds < 1.5 and (self.last_metrics[0] < -0.75 or self.last_metrics[1] > 0.35):
            text = ""
        return text

    def _remember(self, source: str, audio: np.ndarray, text: str, lang: str | None, prob: float,
                  seconds: float) -> None:
        buf = self._recent_audio.setdefault(source, collections.deque())
        buf.append(audio)
        while sum(len(a) for a in buf) > 16000 * DETECT_WINDOW_SEC:
            buf.popleft()
        if text and lang:
            self.tracker.update(lang, prob, max(seconds, 6.0) if prob >= 0.8 else seconds)
            ctx = self._context.setdefault(source, collections.deque(maxlen=4))
            ctx.append(text)

    def _transcribe(self, audio: np.ndarray, final: bool, source: str = "") -> tuple[str, str]:
        model = self.model  # a model switch may replace self.model meanwhile: keep using this one
        seconds = len(audio) / 16000
        lang, prob = self._pick_language(model, audio, seconds, source)
        prompt = self._prompt(source, lang)
        segments, info = model.transcribe(
            audio,
            language=lang,
            beam_size=5 if final else 1,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            # the fallback re-decodes at a higher temperature when the output loops (high compression ratio)
            temperature=[0.0, 0.2, 0.4, 0.6] if final else [0.0, 0.4],
            compression_ratio_threshold=2.2,
            no_repeat_ngram_size=0 if final else 4,
            repetition_penalty=1.0 if final else 1.1,
            max_new_tokens=min(440, int(seconds * 12) + 12),
            initial_prompt=prompt,
        )
        text = self._filter([(s.text, s.avg_logprob, s.no_speech_prob) for s in segments], prompt, seconds)
        lang = lang or info.language
        if final:
            self._remember(source, audio, text, lang, prob, seconds)
        return text, lang
