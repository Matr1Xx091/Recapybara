"""Gemini API (Google AI Studio key) as a drop-in replacement for the Claude Code session.

GeminiSession has the same signals, states and methods as ClaudeSession, so the window and the formula
formatter work with either. The dialog is kept here (Gemini's API is stateless): materials go first as a
user turn with a canned "Готово." reply, so studying them costs no request; then the questions and answers.
"""
import hashlib
import http.client
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.request

from PySide6.QtCore import QObject, Signal

from recapybara.claude.session import BUSY, ERROR, OFF, READY
from recapybara.core.errlog import log_error
from recapybara.core.keys import key_id

API = "https://generativelanguage.googleapis.com/v1beta"
CONTEXT_RESET_EXTRA = 70_000
EFFORT_LEVEL = {"low": "low", "medium": "medium", "high": "high"}
SKIP_MODEL_WORDS = ("embedding", "image", "tts", "live", "audio", "native", "aqa", "imagen", "veo", "robotics",
                    "computer-use", "translate", "decision", "omni")
KEY_HELP = ("Ключ Gemini не указан. Получите бесплатный ключ на aistudio.google.com/apikey и вставьте его "
            "в настройках («Ассистент» → Gemini).")


FALLBACK_MODELS = ("gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-flash-latest")
OVERLOAD_SKIP_SEC = 90  # a model that answered «overloaded» is skipped this long (answers go to a fallback)
_OVERLOADED: dict[str, float] = {}  # real model id -> until


def _real(model: str) -> str:
    from recapybara.core.usage import GEMINI_ALIAS_GUESS
    return GEMINI_ALIAS_GUESS.get(model, model)


class GeminiError(Exception):
    """kind: auth, limit, model, network, blocked, bad_request, other."""

    def __init__(self, kind: str, message: str, retry_after: float = 0.0, limit: int = 0, metric: str = ""):
        super().__init__(message)
        self.kind, self.retry_after, self.limit, self.metric = kind, retry_after, limit, metric
        self.tier = ""  # free | paid, when a limit error reveals it
        self.partial = ""  # text already streamed before the error


def _duration(text: str) -> float:
    m = re.match(r"\s*([\d.]+)\s*(ms|s|m|h)?", text or "")
    if not m:
        return 0.0
    v = float(m.group(1))
    return v / 1000 if m.group(2) == "ms" else v * {"m": 60, "h": 3600}.get(m.group(2) or "s", 1)


def _parse_error(code: int, body: str) -> GeminiError:
    try:
        err = json.loads(body).get("error", {})
    except ValueError:
        err = {}
    msg = str(err.get("message") or body or f"HTTP {code}").strip()
    status = str(err.get("status") or "")
    details = err.get("details") or []
    short = msg.splitlines()[0][:300]
    low = msg.lower()
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        retry, limit, metric = 0.0, 0, ""
        for d in details:
            t = str(d.get("@type", ""))
            if t.endswith("RetryInfo"):
                retry = _duration(str(d.get("retryDelay", "")))
            if t.endswith("QuotaFailure"):
                for v in d.get("violations") or []:
                    metric = str(v.get("quotaId") or v.get("quotaMetric") or metric)
                    try:
                        limit = int(v.get("quotaValue") or limit)
                    except (TypeError, ValueError):
                        pass
        if not retry:
            m = re.search(r"retry in ([\d.]+\s*(?:ms|s|m|h)?)", msg, re.IGNORECASE)
            retry = _duration(m.group(1)) if m else 0.0
        if not limit:
            m = re.search(r"limit:\s*(\d+)", msg)
            limit = int(m.group(1)) if m else 0
        if not metric:
            m = re.search(r"metric:\s*([\w./-]+)", msg)
            metric = m.group(1) if m else ""
        m = metric.lower()
        # which window ran out: named in the quota id when Google sends it, else a long wait means the day
        window = "day" if "day" in m else "minute" if "minute" in m else ("day" if retry > 90 else "minute")
        if "token" in m:
            window = "tokens"
        error = GeminiError("limit", short, retry or 60.0, limit, window)
        # the quota id tells the plan: free-tier quotas are named …FreeTier / free_tier, paid ones are not
        if "free" in m or "free_tier" in low or "freetier" in low:
            error.tier = "free"
        elif m or "spend" in low:
            error.tier = "paid"
        return error
    if "api key not valid" in low or "api_key_invalid" in low or code == 401 or \
            any(d.get("reason") == "API_KEY_INVALID" for d in details if isinstance(d, dict)):
        return GeminiError("auth", "Google отклонил ключ Gemini: проверьте его в настройках.")
    if code == 403:
        return GeminiError("auth", f"Gemini: доступ запрещён ({short}). Проверьте ключ и что API доступен "
                                   "в вашей стране.")
    if code == 404 or "not found" in low and "model" in low:
        return GeminiError("model", "Выбранная модель Gemini недоступна. Выберите другую в настройках.")
    if code in (500, 502, 503, 504):
        return GeminiError("network", "Серверы Gemini перегружены или недоступны. Попробуйте ещё раз.")
    if code == 400:
        return GeminiError("bad_request", f"Gemini: {short}")
    return GeminiError("other", f"Ошибка Gemini {code}: {short}")


def _ctx():
    return ssl.create_default_context()


def _request(method: str, path: str, key: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, method=method)
    req.add_header("x-goog-api-key", key)
    req.add_header("User-Agent", "Recapybara/2")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_ctx())
    except urllib.error.HTTPError as e:
        raise _parse_error(e.code, e.read().decode("utf-8", "replace")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GeminiError("network", f"Нет связи с Gemini: {getattr(e, 'reason', e)}") from None


def list_models(key: str) -> list[tuple[str, str]]:
    """Text chat models available for this key: [(id, display name)], newest first."""
    out, token = [], ""
    for _ in range(5):
        q = "/models?pageSize=200" + (f"&pageToken={token}" if token else "")
        with _request("GET", q, key) as resp:
            data = json.loads(resp.read())
        for m in data.get("models", []):
            mid = str(m.get("name", "")).removeprefix("models/")
            if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            if not mid.startswith("gemini") or any(w in mid for w in SKIP_MODEL_WORDS):
                continue
            out.append((mid, str(m.get("displayName") or mid)))
        token = data.get("nextPageToken") or ""
        if not token:
            break

    def rank(item):
        mid = item[0]
        ver = [float(x) for x in re.findall(r"gemini-(\d+(?:\.\d+)?)", mid)] or [0.0]
        return (-("latest" in mid), "preview" in mid or "exp" in mid, -ver[0], mid)

    return sorted(dict(out).items(), key=rank)


def pick_lite(models: list[str], fallback: str) -> str:
    """A cheap fast model for the formula formatter (separate free quota, many small requests)."""
    for pref in ("gemini-flash-lite-latest",):
        if pref in models:
            return pref
    lites = [m for m in models if "flash-lite" in m and "preview" not in m]
    return lites[0] if lites else fallback


def convert_blocks(blocks: list[dict]) -> list[dict]:
    """Anthropic-style content blocks -> Gemini parts."""
    parts = []
    for b in blocks:
        t = b.get("type")
        if t == "text" and b.get("text"):
            parts.append({"text": b["text"]})
        elif t in ("image", "document"):
            src = b.get("source") or {}
            if src.get("type") == "base64" and src.get("data"):
                parts.append({"inline_data": {"mime_type": src.get("media_type", "application/octet-stream"),
                                              "data": src["data"]}})
    return parts or [{"text": " "}]


class GeminiSession(QObject):
    state_changed = Signal(str, str)
    delta = Signal(str)
    done = Signal(str, float)
    failed = Signal(str)
    cancelled = Signal()
    context_tokens = Signal(int)
    usage = Signal(str, dict)
    limits = Signal(dict)            # unused (Claude subscription windows); kept for the same interface
    gemini_event = Signal(object)    # {"kind": ok|limit|auth, model, tokens, ...} for the usage card

    _chunk = Signal(int, str)
    _status = Signal(int, str)  # gen, «повтор…» while busy
    _key_switch = Signal(int, int, str)  # gen, key index, reason
    key_changed = Signal(int, str)  # the active key changed by itself: index, reason (limit)
    _finished = Signal(int, str, dict, object)  # gen, text, usageMetadata, GeminiError | None

    provider = "gemini"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.api_key = ""
        self.model = "gemini-flash-latest"
        self.effort = "low"
        self.last_model = ""  # the exact version Google answered with (an alias like -latest resolves to it)
        self.system_prompt = ""
        self.warmup: list[dict] = []
        self.materials_tokens = 0
        self.state = OFF
        self.detail = ""
        self.reset_at: int | None = None
        self.dialog = 0
        self.asked = 0
        self.prefix_provider = None
        self._history: list[dict] = []
        self._warm_parts: list[dict] = []
        self._gen = 0
        self._pending: list[dict] | None = None
        self._current_user: dict | None = None
        self._text = ""
        self._started_at = 0.0
        self._no_thinking: set[str] = set()  # models that reject the thinking setting
        self._chunk.connect(self._on_chunk)
        self._finished.connect(self._on_finished)
        self._status.connect(lambda gen, t: self._set_state(BUSY, t) if gen == self._gen and self.state == BUSY
                             else None)
        self.keys: list[tuple[str, str]] = []
        self.key_index = 0
        self.auto_key = True
        self._key_limited: dict[tuple[str, str], float] = {}  # (key id, real model) -> until
        self._key_switch.connect(self._on_key_switch)

    # ---------- public (same as ClaudeSession) ----------
    def configure(self, model: str, effort: str, system_prompt: str, warmup: list[dict], materials_tokens: int,
                  api_key: str | None = None) -> None:
        key = self.api_key if api_key is None else api_key.strip()
        # another key does not start a new dialog: Gemini is stateless, the dialog lives here
        changed = (model, effort, system_prompt, warmup) != (self.model, self.effort, self.system_prompt, self.warmup)
        changed = changed or (not self.api_key and key)
        self.model, self.effort, self.system_prompt = model, effort, system_prompt
        self.warmup, self.materials_tokens, self.api_key = warmup, materials_tokens, key
        self._warm_parts = convert_blocks(warmup) if warmup else []
        if changed and self.state != OFF:
            self.restart()

    def start(self) -> None:
        self._gen += 1
        self.dialog += 1
        self.asked = 0
        self._history = []
        if not self.api_key:
            self._set_state(ERROR, KEY_HELP)
            return
        self._set_state(READY, "материалы добавлены" if self.warmup else "")

    def restart(self) -> None:
        pending = self._pending
        self.start()
        self._pending = pending
        if pending and self.state == READY:
            self._send(pending)

    def ask(self, content: list[dict]) -> None:
        if self.state in (OFF, ERROR):
            self.start()
            if self.state == ERROR:
                self.failed.emit(self.detail)
                return
        if self.state == BUSY:
            self._gen += 1  # drop the answer in progress, like interrupting Claude
        self._send(content)

    def cancel(self) -> None:
        self._pending = None
        if self.state == BUSY:
            self._gen += 1
            self._set_state(READY, "")
            self.cancelled.emit()

    def shutdown(self) -> None:
        self._pending = None
        self._gen += 1
        self._set_state(OFF, "")

    # ---------- internals ----------
    def _on_key_switch(self, _gen: int, index: int, reason: str) -> None:
        if 0 <= index < len(self.keys) and index != self.key_index:
            self.key_index = index
            self.api_key = self.keys[index][1].strip()
            self.key_changed.emit(index, reason)

    def _set_state(self, state: str, detail: str = "") -> None:
        self.state, self.detail = state, detail
        self.state_changed.emit(state, detail)

    def _send(self, content: list[dict]) -> None:
        self._pending = None
        if self.prefix_provider:
            try:
                content = list(self.prefix_provider(self.asked == 0)) + list(content)
            except Exception:  # noqa: BLE001
                pass
        self.asked += 1
        user = {"role": "user", "parts": convert_blocks(content)}
        self._current_user = user
        contents = []
        if self._warm_parts:
            contents += [{"role": "user", "parts": self._warm_parts}, {"role": "model", "parts": [{"text": "Готово."}]}]
        contents += self._history + [user]
        self._text = ""
        self._started_at = time.monotonic()
        self._gen += 1
        gen = self._gen
        self._set_state(BUSY, "")
        threading.Thread(target=self._worker, args=(gen, contents), daemon=True).start()

    def _body(self, contents: list[dict], thinking: bool) -> dict:
        body = {"contents": contents, "generationConfig": {"temperature": 0.4}}
        if self.system_prompt:
            body["systemInstruction"] = {"parts": [{"text": self.system_prompt}]}
        if thinking:
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": EFFORT_LEVEL.get(self.effort, "low")}
        return body

    def _fallback_models(self, exclude: str) -> list[str]:
        """Models with their own quota for when the chosen one is overloaded or out of limit; fresh ones first."""
        out, seen = [], {_real(exclude)}
        for m in FALLBACK_MODELS:
            if _real(m) not in seen:
                out.append(m)
                seen.add(_real(m))
        out.sort(key=lambda m: _OVERLOADED.get(_real(m), 0) > time.time())  # overloaded ones last
        return out[:2]

    def set_keys(self, keys: list, active: int, auto: bool) -> None:
        """Several AI Studio keys ([name, key]); each project has its own limits. auto: a key that hit a limit
        hands the question to the next one."""
        self.keys = [(str(n), str(k)) for n, k in keys if str(k).strip()]
        self.auto_key = auto
        if self.keys:
            self.key_index = min(max(0, active), len(self.keys) - 1)
            self.api_key = self.keys[self.key_index][1].strip()

    def _key_free(self, key: str, model: str) -> bool:
        return self._key_limited.get((key_id(key), _real(model)), 0) <= time.time()

    def _worker(self, gen: int, contents: list[dict]) -> None:
        """Google's free servers often answer 503 «overloaded» or drop the connection. Such a request is repeated
        once, then goes to another model; a model that was just overloaded is skipped for a while (no waiting on
        it every time). A limit hit moves to the next key (if there are several), then to another model."""
        text, usage, error = "", {}, None
        key, key_i = self.api_key, self.key_index
        model = self.model
        now = time.time()
        # a key known to be out of limit for this model: start with another one right away
        if self.auto_key and len(self.keys) > 1 and not self._key_free(key, model):
            for i, (_n, k) in enumerate(self.keys):
                if i != key_i and self._key_free(k, model):
                    key, key_i = k, i
                    self._key_switch.emit(gen, i, "limit")
                    break
        fallbacks = self._fallback_models(model)
        if _OVERLOADED.get(_real(model), 0) > now and fallbacks:
            model = fallbacks.pop(0)  # the chosen model was overloaded a moment ago: do not wait on it again
            self._status.emit(gen, f"{self.model} перегружена у Google, отвечает {model}…")
        thinking = model not in self._no_thinking
        retries = [1.0]
        waited_limit = False
        tried_keys = {key_i}
        while True:
            if gen != self._gen:
                return
            try:
                text, usage = self._stream(gen, self._body(contents, thinking), model, key)
                error = None
                if model == self.model:
                    _OVERLOADED.pop(_real(model), None)
                break
            except GeminiError as e:
                error = e
                log_error(f"Gemini {model} [{self.keys[key_i][0] if key_i < len(self.keys) else '-'}]: "
                          f"{e.kind}: {e}")
                e.model = model
                if e.kind == "bad_request" and thinking and "think" in str(e).lower():
                    self._no_thinking.add(model)
                    thinking = False
                    continue
                if e.kind == "limit" and not e.partial:
                    until = time.time() + e.retry_after
                    self._key_limited[(key_id(key), _real(model))] = until
                    self.gemini_event.emit({"kind": "limit", "model": model, "until": until, "limit": e.limit,
                                            "metric": e.metric, "tier": e.tier, "key": key_id(key)})
                    if e.retry_after <= 8 and not waited_limit:  # a per-minute limit that frees up in seconds
                        waited_limit = True
                        self._status.emit(gen, f"лимит в минуту, жду {e.retry_after:.0f} с…")
                        time.sleep(e.retry_after + 0.5)
                        continue
                    nxt_key = next((i for i, (_n, k) in enumerate(self.keys) if i not in tried_keys
                                    and self._key_free(k, model)), None) if self.auto_key else None
                    if nxt_key is not None:
                        tried_keys.add(nxt_key)
                        old = self.keys[key_i][0] if key_i < len(self.keys) else ""
                        key, key_i = self.keys[nxt_key][1], nxt_key
                        self._key_switch.emit(gen, nxt_key, "limit")
                        self._status.emit(gen, f"у ключа «{old}» лимит, отвечает ключ «{self.keys[nxt_key][0]}»…")
                        waited_limit = False
                        continue
                    if fallbacks:
                        nxt = fallbacks.pop(0)
                        self._status.emit(gen, f"лимит {model} исчерпан, отвечает {nxt}…")
                        model, thinking, retries, waited_limit = nxt, nxt not in self._no_thinking, [1.0], False
                        continue
                    break
                if e.kind != "network" or getattr(e, "partial", ""):
                    break
                if "перегруж" in str(e):
                    _OVERLOADED[_real(model)] = time.time() + OVERLOAD_SKIP_SEC
                if retries:
                    wait = retries.pop(0)
                    self._status.emit(gen, f"сервер Gemini не ответил, повтор через {wait:g} с…")
                    time.sleep(wait)
                    continue
                if fallbacks:
                    old, model = model, fallbacks.pop(0)
                    thinking = model not in self._no_thinking
                    retries = [1.0]
                    self._status.emit(gen, f"{old} перегружена, отвечает {model}…")
                    continue
                break
        if error is not None and getattr(error, "partial", ""):
            # the connection broke in the middle of the answer: keep what came, mark the cut
            text, usage, error = error.partial + "\n\n*(ответ оборвался: пропала связь с Gemini)*", {}, None
        usage = dict(usage)
        usage["usedModel"] = model
        usage["usedKey"] = key_id(key)
        try:
            self._finished.emit(gen, text, usage, error)
        except RuntimeError:
            pass

    def _stream(self, gen: int, body: dict, model: str | None = None, key: str | None = None) -> tuple[str, dict]:
        path = f"/models/{model or self.model}:streamGenerateContent?alt=sse"
        text, usage, block = "", {}, ""
        version = ""
        try:
            resp = _request("POST", path, key or self.api_key, body, timeout=120)
        except GeminiError:
            raise
        try:
            with resp:
                for raw in resp:
                    if gen != self._gen:
                        return text, usage  # cancelled or replaced: stop reading
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if ev.get("error"):
                        err = ev["error"]
                        e = _parse_error(int(err.get("code") or 500), json.dumps({"error": err}))
                        e.partial = text
                        raise e
                    if ev.get("usageMetadata"):
                        usage = dict(ev["usageMetadata"])
                    if ev.get("modelVersion"):
                        version = ev["modelVersion"]
                    if ev.get("promptFeedback", {}).get("blockReason"):
                        block = ev["promptFeedback"]["blockReason"]
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("text") and not part.get("thought"):
                                text += part["text"]
                                try:
                                    self._chunk.emit(gen, part["text"])
                                except RuntimeError:
                                    return text, usage
                        if cand.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION"):
                            block = cand["finishReason"]
        except (OSError, http.client.HTTPException, ValueError) as e:  # reset / incomplete read mid-stream
            err = GeminiError("network", f"Связь с Gemini оборвалась: {e}")
            err.partial = text
            raise err from None
        if not text and block:
            raise GeminiError("blocked", f"Gemini отказался отвечать (фильтр: {block}). Переформулируйте вопрос.")
        if version:
            usage["modelVersion"] = version
        return text, usage

    def _on_chunk(self, gen: int, chunk: str) -> None:
        if gen == self._gen and self.state == BUSY:
            self._text += chunk
            self.delta.emit(chunk)

    def _on_finished(self, gen: int, text: str, usage: dict, error) -> None:
        if gen != self._gen:
            return
        self._set_state(READY, "")
        if error is not None:
            if error.kind == "limit":
                what = {"day": "запросов в день", "minute": "запросов в минуту", "tokens": "токенов в минуту"}
                wait = round(error.retry_after)
                wait_txt = f"{wait} с" if wait < 120 else f"{round(wait / 60)} мин" if wait < 7200 else \
                    f"{round(wait / 3600)} ч"
                plan = "бесплатный лимит" if error.tier != "paid" else "лимит"
                msg = (f"Достигнут {plan} Gemini для {getattr(error, 'model', '') or self.model}"
                       + (f" ({error.limit} {what.get(error.metric, '')})" if error.limit else "")
                       + f". Повторите через {wait_txt} или выберите другую модель (у каждой свой лимит).")
            else:
                if error.kind == "auth":
                    self.gemini_event.emit({"kind": "auth", "model": self.model, "message": str(error),
                                            "key": key_id(self.api_key)})
                msg = str(error)
                if error.kind == "network":
                    msg += " Запрос уже повторялся, в том числе к другим моделям: Google сейчас перегружен."
            self.failed.emit(msg)
            return
        used = str(usage.get("usedModel") or self.model)
        self.last_model = str(usage.get("modelVersion") or used)
        prompt = int(usage.get("promptTokenCount") or 0)
        cached = int(usage.get("cachedContentTokenCount") or 0)
        out = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
        ctx = prompt + out
        self.gemini_event.emit({"kind": "ok", "model": used, "version": self.last_model, "tokens": ctx,
                                "key": str(usage.get("usedKey") or key_id(self.api_key))})
        if ctx:
            self.context_tokens.emit(ctx)
            self.usage.emit("question", {"input": max(0, prompt - cached), "cache_write": 0, "cache_read": cached,
                                         "output": out, "cost": 0.0})
        if not text.strip():
            self.failed.emit("Gemini вернул пустой ответ. Попробуйте ещё раз.")
            return
        self._history += [self._current_user, {"role": "model", "parts": [{"text": text}]}]
        self.done.emit(text, time.monotonic() - self._started_at)
        limit = self.reset_at if self.reset_at else self.materials_tokens + CONTEXT_RESET_EXTRA
        if ctx > limit:
            self.start()
            self._set_state(READY, "начат новый диалог: контекст разросся")


def check_key(key: str) -> tuple[bool, str, list[tuple[str, str]]]:
    """(ok, text, models) for the settings «Проверить» button."""
    if not key.strip():
        return False, "Вставьте ключ Gemini", []
    try:
        models = list_models(key.strip())
    except GeminiError as e:
        return False, str(e), []
    if not models:
        return False, "Ключ работает, но текстовых моделей Gemini для него нет", []
    return True, f"Ключ работает · моделей: {len(models)}", models
