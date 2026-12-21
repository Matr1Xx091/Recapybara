"""«Тест моделей»: one real short request to a model, measured. Also used to check a service after «Перезапустить».

Every function returns a dict:
  ok: bool, kind: ok | limit | missing (the model is not available) | auth | network | error,
  seconds: wall time, answer: the text, model_id: the exact id that answered, error: message,
  usage: {input, output, cost} (cost in $ for Claude, 0 elsewhere), plus provider specific extras.
"""
import json
import subprocess
import tempfile
import time

PROMPT = "Сколько будет 17 × 23? Ответь только числом."
EXPECTED = "391"
SYSTEM = "Отвечай одним числом, без пояснений."
TIMEOUT_SEC = 90


def _result(**kw) -> dict:
    out = {"ok": False, "kind": "error", "seconds": 0.0, "answer": "", "model_id": "", "error": "",
           "usage": {"input": 0, "output": 0, "cost": 0.0}}
    out.update(kw)
    out["correct"] = EXPECTED in out["answer"].replace(" ", "")
    return out


def test_claude(model: str) -> dict:
    """claude -p with the subscription, no tools: the time includes the start of Claude Code (as in a session's
    first question). Extra: limits = rate_limit_info of the subscription, if the CLI sent it."""
    from recapybara.claude.cli import CREATE_NO_WINDOW, classify_error, find_claude
    exe = find_claude()
    if not exe:
        return _result(kind="error", error="Claude Code не установлен")
    args = [exe, "-p", PROMPT, "--output-format", "stream-json", "--verbose", "--model", model, "--tools", "",
            "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands",
            "--system-prompt", SYSTEM]
    t = time.monotonic()
    try:
        out = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SEC,
                             creationflags=CREATE_NO_WINDOW, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        return _result(kind="network", seconds=time.monotonic() - t, error=f"Нет ответа за {TIMEOUT_SEC} с")
    except OSError as e:
        return _result(error=f"Не удалось запустить Claude Code: {e}")
    seconds = time.monotonic() - t
    model_id, limits, err_code, err_text, final = "", None, "", "", None
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "assistant":
            model_id = (ev.get("message") or {}).get("model") or model_id
            if ev.get("error"):
                err_code = str(ev["error"])
                content = (ev.get("message") or {}).get("content") or []
                err_text = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        elif kind == "rate_limit_event":
            limits = ev.get("rate_limit_info") or limits
        elif kind == "result":
            final = ev
    if final is None:
        text = err_text or out.stderr.decode("utf-8", "replace") or "Claude Code ничего не ответил"
        return _result(kind=_claude_kind(text, err_code), seconds=seconds, error=classify_error(text, err_code),
                       limits=limits)
    usage = final.get("usage") or {}
    u = {"input": sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                        "cache_creation_input_tokens")),
         "output": int(usage.get("output_tokens") or 0), "cost": float(final.get("total_cost_usd") or 0.0)}
    if final.get("is_error") or err_code:
        text = err_text or str(final.get("result") or "")
        return _result(kind=_claude_kind(text, err_code), seconds=seconds, error=classify_error(text, err_code),
                       usage=u, limits=limits, model_id=model_id)
    answer = str(final.get("result") or "").strip()
    if not answer:
        return _result(seconds=seconds, error="Пустой ответ", usage=u, limits=limits, model_id=model_id)
    return _result(ok=True, kind="ok", seconds=seconds, answer=answer, usage=u, limits=limits,
                   model_id=model_id or model)


def _claude_kind(text: str, code: str) -> str:
    t = f"{code} {text}".lower()
    if "model_not_found" in t or "issue with the selected model" in t or "not available" in t and "model" in t:
        return "missing"
    if any(k in t for k in ("rate_limit", "usage limit", "limit reached", "429", "hit your limit", "overloaded")):
        return "limit"
    if any(k in t for k in ("authentication", "not logged in", "login", "401", "oauth")):
        return "auth"
    if any(k in t for k in ("network", "enotfound", "econn", "etimedout", "fetch failed", "offline", "socket")):
        return "network"
    return "error"


def test_gemini(key: str, model: str) -> dict:
    """One generateContent request. Extra: tokens (total, for the usage of the key)."""
    from recapybara.claude.gemini import GeminiError, _request
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": PROMPT}]}]}
    t = time.monotonic()
    try:
        with _request("POST", f"/models/{model}:generateContent", key, body, timeout=TIMEOUT_SEC) as resp:
            data = json.loads(resp.read())
    except GeminiError as e:
        kind = {"limit": "limit", "model": "missing", "bad_request": "missing", "auth": "auth",
                "network": "network"}.get(e.kind, "error")
        return _result(kind=kind, seconds=time.monotonic() - t, error=str(e), limit_error=e)
    except (OSError, ValueError) as e:
        return _result(kind="network", seconds=time.monotonic() - t, error=f"Связь с Gemini оборвалась: {e}")
    seconds = time.monotonic() - t
    text = ""
    for cand in data.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            if part.get("text") and not part.get("thought"):
                text += part["text"]
    meta = data.get("usageMetadata") or {}
    inp = int(meta.get("promptTokenCount") or 0)
    outp = int(meta.get("candidatesTokenCount") or 0) + int(meta.get("thoughtsTokenCount") or 0)
    version = str(data.get("modelVersion") or model)
    u = {"input": inp, "output": outp, "cost": 0.0}
    if not text.strip():
        block = (data.get("promptFeedback") or {}).get("blockReason") or ""
        return _result(seconds=seconds, error="Пустой ответ" + (f" (фильтр: {block})" if block else ""),
                       usage=u, model_id=version, tokens=inp + outp)
    return _result(ok=True, kind="ok", seconds=seconds, answer=text.strip(), usage=u, model_id=version,
                   tokens=inp + outp)


def test_groq(key: str, model: str) -> dict:
    """Speech recognition of one second of silence (Groq bills at least 10 s of audio for any request)."""
    import numpy as np

    from recapybara.audio.groq_stt import GroqClient, GroqError
    client = GroqClient(key, model)
    t = time.monotonic()
    try:
        res = client.transcribe(np.zeros(16000, dtype=np.float32), "ru", None)
    except GroqError as e:
        kind = {"limit": "limit", "auth": "auth", "network": "network", "bad_request": "missing"}.get(e.kind, "error")
        return _result(kind=kind, seconds=time.monotonic() - t, error=str(e))
    seconds = time.monotonic() - t
    text = str(res.get("text") or "").strip()
    return _result(ok=True, kind="ok", seconds=seconds, answer=text or "(тишина распознана как тишина)",
                   model_id=model, headers=dict(client.limits), audio=1.0)


def test_chatgpt(model: str) -> dict:
    """One question to ChatGPT by the subscription through Codex (a fresh app-server: the time includes its start).
    Extra: limits = the subscription windows in Claude's shape, if Codex sent them."""
    from recapybara.claude.chatgpt import ask_once, classify_error
    t = time.monotonic()
    r = ask_once(model, PROMPT, SYSTEM, timeout=TIMEOUT_SEC)
    seconds = r.get("seconds") or time.monotonic() - t
    u = {"input": r["usage"]["input"], "output": r["usage"]["output"], "cost": 0.0} if r.get("usage") else None
    if r.get("ok"):
        return _result(ok=True, kind="ok", seconds=seconds, answer=r["answer"], model_id=r.get("model_id") or model,
                       usage=u or {"input": 0, "output": 0, "cost": 0.0}, limits=r.get("limits"))
    code = str(r.get("code") or "")
    kind = {"missing": "error", "modelNotFound": "missing", "badRequest": "missing", "unauthorized": "auth",
            "usageLimitExceeded": "limit", "rateLimitExceeded": "limit", "network": "network",
            "httpConnectionFailed": "network", "responseStreamConnectionFailed": "network",
            "responseStreamDisconnected": "network", "serverOverloaded": "network"}.get(code, "error")
    low = (r.get("error") or "").lower()
    if kind == "error" and "model" in low and ("not" in low or "unsupported" in low):
        kind = "missing"
    error = r.get("error") or "нет ответа"
    if code != "missing":
        error = classify_error(error, code)
    return _result(kind=kind, seconds=seconds, error=error, model_id=r.get("model_id") or model,
                   usage=u or {"input": 0, "output": 0, "cost": 0.0}, limits=r.get("limits"))


def test_gemini_live(key: str, languages: list[str] | None = None) -> dict:
    """Gemini Transcribe Live 1: opens a stream, sends a second of silence and closes it (no speech, so no text:
    the check is that Google accepts the key, the model and the sound)."""
    import base64

    from recapybara.audio.gemini_live import MODEL, URL, GeminiLive, classify
    from websockets.sync.client import connect
    eng = GeminiLive([["", key]], 0, False, languages or ["ru"], "")
    t = time.monotonic()
    try:
        with connect(URL + key.strip(), max_size=None, open_timeout=15, close_timeout=2) as ws:
            ws.send(json.dumps({"setup": eng.setup()}))
            first = json.loads(ws.recv(timeout=15))
            if "setupComplete" not in first:
                return _result(seconds=time.monotonic() - t, error=f"Неожиданный ответ: {str(first)[:120]}",
                               model_id=MODEL)
            ready = time.monotonic() - t
            pcm = base64.b64encode(bytes(32000)).decode("ascii")
            ws.send(json.dumps({"realtimeInput": {"audio": {"data": pcm, "mimeType": "audio/pcm;rate=16000"}}}))
            ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
            try:
                ws.recv(timeout=1.5)  # Google may say nothing about silence: that is fine
            except TimeoutError:
                pass
    except Exception as e:  # noqa: BLE001
        rcvd = getattr(e, "rcvd", None)
        err = classify(getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or str(e))
        kind = {"auth": "auth", "limit": "limit", "model": "missing", "network": "network"}.get(err.kind, "error")
        return _result(kind=kind, seconds=time.monotonic() - t, error=str(err), model_id=MODEL)
    return _result(ok=True, kind="ok", seconds=ready, model_id=MODEL, live=True,
                   answer=f"поток открыт за {ready:.1f} с, звук принят — Google готов распознавать".replace(".", ",", 1))
