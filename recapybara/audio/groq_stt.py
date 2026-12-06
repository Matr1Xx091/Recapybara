"""Groq cloud Whisper (free tier): one HTTP request per phrase, standard library only."""
import io
import json
import re
import ssl
import urllib.error
import urllib.request
import uuid
import wave

import numpy as np

API = "https://api.groq.com/openai/v1"
TIMEOUT_SEC = 30
# Groq returns language names in verbose_json; map them back to our codes
LANG_NAMES = {"ukrainian": "uk", "russian": "ru", "english": "en", "uk": "uk", "ru": "ru", "en": "en"}
_DURATION_RE = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?")


class GroqError(Exception):
    """kind: auth (bad key), limit (rate limit, see retry_after), network, bad_request, other."""

    def __init__(self, kind: str, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


def parse_duration(text: str) -> float:
    """'7m32.5s' / '2h1m' / '850ms' / '12' -> seconds."""
    text = (text or "").strip()
    if not text:
        return 0.0
    if text.endswith("ms"):
        try:
            return float(text[:-2]) / 1000
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    m = _DURATION_RE.fullmatch(text)
    if not m or not any(m.groups()):
        return 0.0
    h, mi, s = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def to_wav(audio: np.ndarray, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


def _multipart(fields: dict, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields.items():
        if v is None or v == "":
            continue
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
              f"Content-Type: audio/wav\r\n\r\n".encode())
    out.write(file_bytes)
    out.write(f"\r\n--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def _retry_after(headers, body: str) -> float:
    for name in ("retry-after", "x-ratelimit-reset-audio-seconds", "x-ratelimit-reset-requests"):
        v = parse_duration(headers.get(name, "") if headers else "")
        if v > 0:
            return v
    m = re.search(r"try again in ([0-9hms.]+)", body)
    return parse_duration(m.group(1)) if m else 60.0


def _api_message(body: str) -> str:
    try:
        return json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return body.strip()[:200]


class GroqClient:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key.strip()
        self.model = model
        self.limits: dict[str, str] = {}  # last x-ratelimit-* headers
        self._ctx = ssl.create_default_context()

    def _request(self, path: str, data: bytes | None = None, content_type: str = "") -> tuple[bytes, dict]:
        req = urllib.request.Request(f"{API}{path}", data=data, method="POST" if data is not None else "GET")
        req.add_header("Authorization", f"Bearer {self.api_key}")
        req.add_header("User-Agent", "Recapybara/2")
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SEC, context=self._ctx) as resp:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.read(), headers
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            msg = _api_message(body)
            if e.code in (401, 403):
                raise GroqError("auth", f"Groq отклонил ключ ({e.code}): {msg}") from None
            if e.code == 429:
                raise GroqError("limit", msg, _retry_after(headers, body)) from None
            if e.code in (400, 413, 422):
                raise GroqError("bad_request", f"Groq: {msg}") from None
            if e.code >= 500:
                raise GroqError("network", f"Groq недоступен ({e.code})") from None
            raise GroqError("other", f"Groq {e.code}: {msg}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise GroqError("network", f"Нет связи с Groq: {reason}") from None

    def check(self) -> str:
        """Validates the key without spending the audio limit. Returns a short description."""
        body, _ = self._request("/models")
        ids = {m.get("id") for m in json.loads(body).get("data", [])}
        if self.model not in ids:
            return f"ключ работает, но модель {self.model} недоступна"
        return "ключ работает"

    def transcribe(self, audio: np.ndarray, language: str | None, prompt: str | None) -> dict:
        data, ctype = _multipart({"model": self.model, "language": language or "", "prompt": prompt or "",
                                  "response_format": "verbose_json", "temperature": "0"}, to_wav(audio))
        body, headers = self._request("/audio/transcriptions", data, ctype)
        self.limits = {k: v for k, v in headers.items() if k.startswith("x-ratelimit")}
        result = json.loads(body)
        lang = str(result.get("language") or "").lower()
        result["language_code"] = LANG_NAMES.get(lang, "")
        return result
