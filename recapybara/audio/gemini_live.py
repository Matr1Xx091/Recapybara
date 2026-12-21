"""Gemini Transcribe Live 1: streaming speech recognition over the Gemini Live API (one WebSocket per source).

The sound goes to Google only while someone speaks (a local VAD opens the stream with 0.3 s of sound before the
speech and closes the utterance after a pause), so silence costs nothing and the connection is not kept busy.
Google answers with a draft that keeps updating (grey text) and a final line after each pause. A stream lives up to
10 minutes; it is reopened by itself. Errors: a rejected key hands over to the next AI Studio key, a limit or a
network problem pauses Gemini for a while (the session lets Groq / the PC recognize meanwhile).
"""
import base64
import collections
import json
import queue
import re
import threading
import time

import numpy as np
import webrtcvad
from PySide6.QtCore import QObject, Signal

from recapybara.core.errlog import log_error
from recapybara.core.keys import key_id

MODEL = "gemini-transcribe-live-1"
MODEL_TITLE = "Transcribe Live 1"
URL = ("wss://generativelanguage.googleapis.com/ws/"
       "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key=")
RATE = 16000
FRAME = RATE * 30 // 1000         # 30 ms frames for the local VAD
CHUNK_BYTES = RATE * 2 // 10      # 100 ms of PCM16 per message (Google's recommendation)
PREROLL_FRAMES = 10               # 0.3 s of sound before the speech
END_SILENCE_FRAMES = 40           # 1.2 s of silence ends the utterance: Google finalizes the text at once
IDLE_CLOSE_SEC = 75               # Google closes a stream after 120 s without data: close it ourselves earlier
LIMIT_PAUSE_SEC = 60
NETWORK_PAUSE_SEC = 20
LANG_CODES = {"uk": "uk-UA", "ru": "ru-RU", "en": "en-US"}
# how long a transcript line may get: (after this many seconds a short pause ends the line, after this many it ends
# anyway, Google's own end-of-phrase silence in ms). A lecturer barely pauses: without these the whole minute of
# speech became one huge line.
# Google ignores the end of a phrase longer than ≈15 s, so the hard limit stays below that.
LIVE_CHUNKS = {"short": (3.0, 7.0, 400), "balanced": (5.0, 10.0, 600), "long": (8.0, 12.0, 800)}
WORD_GAP_FRAMES = 2               # past the limit the line ends at the next gap between words (60 ms)…
HARD_EXTRA_SEC = 2.0              # …or this much later anyway
FINAL_WAIT_SEC = 2.0              # no final line this long after the end of a phrase: the draft becomes the line
SHORT_PAUSE_FRAMES = 6            # 0.18 s: a breath between words is enough to cut a long line there
WORD_RE = re.compile(r"\w+", re.UNICODE)


class LiveError(Exception):
    """kind: auth (key rejected), limit, model (not available), network, other."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def classify(code: int | None, reason: str) -> LiveError:
    r = (reason or "").lower()
    if "api key" in r or "api_key" in r or "permission" in r or "unauthenticated" in r or code == 1007 and "key" in r:
        return LiveError("auth", "Google отклонил ключ Gemini для распознавания: проверьте его в настройках.")
    if "quota" in r or "resource_exhausted" in r or "rate limit" in r or "exceeded" in r:
        return LiveError("limit", "Лимит Gemini Live исчерпан" + (f" ({reason[:120]})" if reason else ""))
    if "not found" in r or "not supported" in r:
        return LiveError("model", f"Модель {MODEL} недоступна для этого ключа.")
    if "location" in r or "region" in r or "country" in r:
        return LiveError("auth", "Gemini Live недоступен в вашей стране для этого ключа.")
    return LiveError("network", f"Связь с Gemini Live прервалась ({code or '—'}: {reason[:120] or 'нет ответа'})")


def _clean(text: str) -> str:
    """«, умноженный на 2x» -> «умноженный на 2x»: a line cut in the middle of a sentence starts with its comma."""
    return text.strip().lstrip(",.;:…—- ").strip()


def strip_done(done: str, text: str) -> str:
    """Google sometimes keeps a phrase that was already put in the transcript (the draft became the line because
    its final was late) and sends it again at the start of the next text: cut that start off."""
    if not done or not text:
        return text
    dw = [w.lower() for w in WORD_RE.findall(done)]
    matches = list(WORD_RE.finditer(text))
    tw = [m.group().lower() for m in matches]
    best = (0, 0)  # (matched words, where the new text starts)
    for k in range(3):  # the two texts may start a word or two apart («вне|шнюю» cut in the middle of a word)
        for j in range(3):
            n = 0
            while k + n < len(dw) and j + n < len(tw) and dw[k + n] == tw[j + n]:
                n += 1
            if n > best[0]:
                best = (n, j + n)
    n, end = best
    if n < max(2, int(len(dw) * 0.8)):
        return text
    return _clean(text[matches[end - 1].end():]) if end < len(matches) else ""


def strip_overlap(prev: str, text: str) -> str:
    """A new draft often starts with the tail of the previous final line: «сложной функции. Найдите» after
    «…производную сложной функции.» -> «Найдите»."""
    text = text.strip()
    if not prev or not text:
        return text
    pw = [w.lower() for w in WORD_RE.findall(prev)][-40:]
    matches = list(WORD_RE.finditer(text))
    tw = [m.group().lower() for m in matches]
    for n in range(min(len(pw), len(tw)), 0, -1):
        if pw[-n:] == tw[:n]:
            rest = text[matches[n - 1].end():] if n < len(matches) else ""
            return rest.lstrip(" .,;:!?…—-").strip()
    return text


class _Utterance:
    """Wall-clock times of the sound sent in one connection: Google reports offsets in the sent audio."""

    def __init__(self):
        self.marks: list[tuple[float, float]] = []  # (offset in sent audio, wall time of that audio)
        self.sent = 0.0

    def add(self, seconds: float, wall: float) -> None:
        self.marks.append((self.sent, wall))
        self.sent += seconds
        del self.marks[:-3000]

    def wall_at(self, offset: float) -> float:
        best = None
        for off, wall in reversed(self.marks):
            if off <= offset:
                best = wall + (offset - off)
                break
        return best if best is not None else time.time()


class LiveStream:
    """One source («them» / «me»): local VAD + a sender thread with its WebSocket."""

    def __init__(self, engine: "GeminiLive", source: str):
        self.engine = engine
        self.source = source
        self.vad = webrtcvad.Vad(2)
        self.ring: collections.deque = collections.deque(maxlen=PREROLL_FRAMES)
        self.triggered = False
        self.silence = 0
        self.frames = 0               # frames in the current line
        self._pending = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()
        self.q: queue.Queue = queue.Queue()
        self.seg_id = 0
        self.prev_final = ""
        self.draft_start = 0.0
        self.draft_text = ""
        self.dropping = False   # paused / muted: what Google still sends about that sound is ignored
        self.rx = threading.Lock()  # the line state below is shared by the receiver and the sender (watchdog)
        self.end_at = 0.0           # when the last phrase was ended by us; its final line is awaited
        self.done = ""              # a draft that became a line without Google's final: cut it from what follows
        self.activity_start = 0.0
        self.ws = None
        self.timeline = _Utterance()
        self._stop = False
        self._sent_since = 0.0
        threading.Thread(target=self._run, daemon=True, name=f"gemini-live-{source}").start()

    # ---------- the audio thread (AudioCapture) ----------
    def feed(self, samples: np.ndarray) -> None:
        with self._lock:
            data = np.concatenate([self._pending, samples]) if self._pending.size else samples
            n = len(data) // FRAME * FRAME
            now = time.time()
            frames = n // FRAME
            for i in range(frames):
                frame = data[i * FRAME:(i + 1) * FRAME]
                self._frame(frame, now - (frames - i) * 0.03)
            self._pending = data[n:].copy()

    def idle(self, ms: int) -> None:
        if self.triggered:
            self.feed(np.zeros(RATE * ms // 1000, dtype=np.float32))

    def finish(self) -> None:
        """The sound goes elsewhere now (another way picked): the line that was being spoken is finished and kept."""
        with self._lock:
            self._pending = np.zeros(0, dtype=np.float32)
            self.ring.clear()
            if self.triggered:
                self.triggered = False
                self.q.put(("end", None, 0.0))

    def reset(self) -> None:
        """Pause / mute / the source stopped: the utterance ends now, its draft is dropped."""
        with self._lock:
            self._pending = np.zeros(0, dtype=np.float32)
            self.ring.clear()
            if self.triggered:
                self.triggered = False
                self.q.put(("end", None, 0.0))
            self.q.put(("drop", None, 0.0))

    def _speech(self, frame: np.ndarray) -> bool:
        if float(np.sqrt(np.mean(frame * frame))) < 0.004:
            return False
        return self.vad.is_speech((np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes(), RATE)

    def _frame(self, frame: np.ndarray, wall: float) -> None:
        speech = self._speech(frame)
        if not self.triggered:
            self.ring.append((frame, speech, wall))
            if sum(s for _, s, _ in self.ring) >= 0.6 * self.ring.maxlen:
                self.triggered = True
                self.silence = 0
                self.frames = len(self.ring)
                for f, _s, w in self.ring:
                    self.q.put(("audio", f, w))
                self.ring.clear()
            return
        self.q.put(("audio", frame, wall))
        self.silence = 0 if speech else self.silence + 1
        self.frames += 1
        if self.silence >= END_SILENCE_FRAMES:
            self.triggered = False
            self.q.put(("end", None, 0.0))
            return
        soft, hard, _ms = LIVE_CHUNKS.get(self.engine.chunk, LIVE_CHUNKS["balanced"])
        seconds = self.frames * FRAME / RATE
        if (seconds >= soft and self.silence >= SHORT_PAUSE_FRAMES) or (seconds >= hard and self.silence >= WORD_GAP_FRAMES) \
                or seconds >= hard + HARD_EXTRA_SEC:
            self.frames = 0  # the line ends here, the speech goes on into the next one
            self.q.put(("end", None, 0.0))

    def stop(self) -> None:
        self._stop = True
        self.q.put(("stop", None, 0.0))

    # ---------- the sender thread ----------
    def _run(self) -> None:
        buf = bytearray()
        buf_wall = 0.0
        last_data = time.monotonic()
        while not self._stop:
            self._watch_final()
            try:
                kind, frame, wall = self.q.get(timeout=1.0)
            except queue.Empty:
                if self.ws is not None and time.monotonic() - last_data > IDLE_CLOSE_SEC:
                    self._close()
                continue
            if kind == "stop":
                break
            if kind == "renew":  # new settings for Google: reconnect, but not in the middle of a phrase
                if not buf and not self.triggered:
                    self._close()
                continue
            if kind == "drop":
                self.dropping = True
                with self.rx:
                    self.end_at = 0.0
                    self._emit_draft("")
                continue
            if kind == "audio":
                self.dropping = False
                if not self.engine.usable():
                    buf.clear()
                    continue
                if not buf:
                    buf_wall = wall
                buf += (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
                if len(buf) >= CHUNK_BYTES:
                    self._send_audio(bytes(buf), buf_wall)
                    buf.clear()
                last_data = time.monotonic()
            elif kind == "end":
                if buf and self.engine.usable():
                    self._send_audio(bytes(buf), buf_wall)
                buf.clear()
                if self.ws is not None and self._send({"realtimeInput": {"audioStreamEnd": True}}):
                    with self.rx:
                        if self.draft_start and not self.end_at:
                            self.end_at = time.monotonic()
                last_data = time.monotonic()
        self._close()

    def _watch_final(self) -> None:
        """Google did not finish the phrase we ended (it happens in non-stop speech): the draft becomes the line,
        so lines keep their length."""
        with self.rx:
            if not self.end_at or time.monotonic() - self.end_at < FINAL_WAIT_SEC:
                return
            self.end_at = 0.0
            if not self.draft_start or not self.draft_text or self.dropping:
                return
            started, text = self.draft_start, self.draft_text
            self.draft_start, self.draft_text = 0.0, ""
            self.seg_id += 1
            self.prev_final = text
            self.done = (self.done + " " + text).strip()[-2000:]
            seg = self.seg_id
        self.engine.emit_result(self.source, seg, text, True, "", started)

    def _send_audio(self, pcm: bytes, wall: float) -> None:
        if self.ws is None and not self._connect():
            return
        msg = {"realtimeInput": {"audio": {"data": base64.b64encode(pcm).decode("ascii"),
                                           "mimeType": f"audio/pcm;rate={RATE}"}}}
        if not self._send(msg):  # the stream ended (10 minutes, goAway): open a new one and resend
            if not self._connect() or not self._send(msg):
                return
        self.timeline.add(len(pcm) / 2 / RATE, wall)
        self.engine.add_audio(len(pcm) / 2 / RATE)

    def _send(self, msg: dict) -> bool:
        ws = self.ws
        if ws is None:
            return False
        try:
            ws.send(json.dumps(msg))
            return True
        except Exception:  # noqa: BLE001 - closed by Google: reconnect on the next chunk
            self._close()
            return False

    def _connect(self) -> bool:
        from websockets.sync.client import connect
        key = self.engine.current_key()
        if not key:
            self.engine.report(LiveError("auth", "Ключ Gemini не указан: добавьте его в настройках "
                                                 "(«Ассистент» → Gemini, бесплатно на aistudio.google.com/apikey)."),
                               "")
            return False
        try:
            ws = connect(URL + key, max_size=None, open_timeout=10, close_timeout=2,
                         additional_headers={"User-Agent": "Recapybara/2.3"})
            ws.send(json.dumps({"setup": self.engine.setup()}))
            first = json.loads(ws.recv(timeout=10))
            if "setupComplete" not in first:
                ws.close()
                raise LiveError("other", f"Gemini Live: неожиданный ответ {str(first)[:120]}")
        except LiveError as e:
            self.engine.report(e, key)
            return False
        except Exception as e:  # noqa: BLE001 - handshake / close codes
            rcvd = getattr(e, "rcvd", None)
            err = classify(getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or str(e))
            self.engine.report(err, key)
            return False
        self.ws = ws
        self.timeline = _Utterance()
        self.engine.connected(key)
        threading.Thread(target=self._receive, args=(ws, self.timeline, key), daemon=True,
                         name=f"gemini-live-rx-{self.source}").start()
        return True

    def _close(self) -> None:
        ws, self.ws = self.ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------- the receiver thread (one per connection) ----------
    def _receive(self, ws, timeline: _Utterance, key: str) -> None:
        try:
            for raw in ws:
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                if self.dropping:
                    continue
                va = m.get("voiceActivity") or {}
                if va.get("type") == "ACTIVITY_START":
                    self.activity_start = timeline.wall_at(_seconds(va.get("audioOffset")))
                sc = m.get("serverContent") or {}
                if "interimInputTranscription" in sc:
                    raw_text = str(sc["interimInputTranscription"].get("text") or "")
                    with self.rx:
                        text = _clean(strip_overlap(self.prev_final, strip_done(self.done, raw_text)))
                        if text:
                            if not self.draft_start:
                                self.draft_start = self.activity_start or time.time() - 1.0
                            self._emit_draft(text)
                if "inputTranscription" in sc:
                    tr = sc["inputTranscription"]
                    with self.rx:
                        text = str(tr.get("text") or "").strip()
                        if self.done:  # the final of a phrase whose draft already became a line
                            text = strip_done(self.done, text)
                            self.done = ""
                        text = _clean(text)
                        started = self.draft_start or self.activity_start or time.time() - 1.0
                        had_draft = bool(self.draft_start)
                        self.draft_start = 0.0
                        self.draft_text = ""
                        self.activity_start = 0.0
                        self.end_at = 0.0
                        lang = str(tr.get("languageCode") or "")[:2].lower()
                        if text:
                            self.prev_final = text
                        if text or had_draft:
                            self.seg_id += 1
                            self.engine.emit_result(self.source, self.seg_id, text, True, lang, started)
                if m.get("goAway"):
                    break  # the stream ends soon: the next chunk opens a new one
        except Exception as e:  # noqa: BLE001
            rcvd = getattr(e, "rcvd", None)
            code, reason = getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or ""
            if code not in (None, 1000, 1001) and not ("duration" in reason.lower() or "deadline" in reason.lower()):
                err = classify(code, reason)
                if err.kind != "network":
                    self.engine.report(err, key)
                else:
                    log_error(f"Gemini Live {self.source}: {code} {reason}")
        finally:
            if self.ws is ws:
                self.ws = None
            with self.rx:
                if self.draft_start and not self.dropping:  # closed in the middle of an utterance: keep the draft
                    started, text = self.draft_start, self.draft_text
                    self.draft_start, self.draft_text = 0.0, ""
                    self.end_at = 0.0
                    self.seg_id += 1
                    if text:
                        self.prev_final = text
                    self.engine.emit_result(self.source, self.seg_id, text, True, "", started)
                self.done = ""  # a new connection does not repeat the old phrases

    def _emit_draft(self, text: str) -> None:
        if text:
            self.draft_text = text
            self.engine.emit_result(self.source, self.seg_id + 1, text, False, "", self.draft_start or time.time())
        elif self.draft_start:
            self.draft_start = 0.0
            self.draft_text = ""
            self.seg_id += 1
            self.engine.emit_result(self.source, self.seg_id, "", True, "", time.time())


class _NullSink:
    def feed(self, samples) -> None:
        pass

    def finish(self) -> None:
        pass

    def idle(self, ms: int) -> None:
        pass

    def reset(self) -> None:
        pass


_NULL = _NullSink()


def _seconds(text) -> float:
    try:
        return float(str(text or "0").rstrip("s"))
    except ValueError:
        return 0.0


class GeminiLive(QObject):
    """The engine for all sources. Signals mirror SttEngine where the session needs them."""

    result = Signal(str, int, str, bool, str, float)  # source, seg_id, text, is_final, language, started_at
    state = Signal(str, bool)       # label for the status chip, busy (paused / no key)
    problem = Signal(str, str)      # kind (auth | limit | model | network | other), text
    key_switched = Signal(int, str)  # another AI Studio key took over by itself (index, reason)
    recovered = Signal()

    def __init__(self, keys: list, active: int, auto: bool, languages: list[str], terms: str, parent=None,
                 chunk: str = "balanced"):
        super().__init__(parent)
        self.chunk = chunk if chunk in LIVE_CHUNKS else "balanced"  # how long transcript lines get
        self.keys = [(str(n), str(k).strip()) for n, k in keys if str(k).strip()]
        self.key_index = min(max(0, active), max(0, len(self.keys) - 1))
        self.auto = auto
        self.languages = list(languages)
        self.terms = terms
        self.streams: dict[str, LiveStream] = {}
        self.paused_until = 0.0
        self.dead = ""               # a problem that waits for the user (key rejected, model gone)
        self._blocked: dict[str, float] = {}  # key id -> until
        self.seconds = 0.0           # audio sent in this session
        self._lock = threading.Lock()
        self._last_label = ""
        self._stopped = False

    # ---------- from the session (UI thread) ----------
    def stream(self, source: str):
        s = self.streams.get(source)
        if s is None:
            if self._stopped:
                return _NULL  # the audio thread may still deliver a last chunk after the engine stopped
            s = self.streams[source] = LiveStream(self, source)
        return s

    def stop(self) -> None:
        self._stopped = True
        for s in self.streams.values():
            s.stop()
        self.streams.clear()

    def set_keys(self, keys: list, active: int, auto: bool) -> None:
        with self._lock:
            new = [(str(n), str(k).strip()) for n, k in keys if str(k).strip()]
            if new != self.keys:
                self.dead = ""
                self.paused_until = 0.0
            self.keys, self.auto = new, auto
            self.key_index = min(max(0, active), max(0, len(self.keys) - 1))
        self.refresh_label()

    def set_languages(self, languages: list[str], terms: str) -> None:
        self.languages, self.terms = list(languages), terms

    def set_chunking(self, preset: str) -> None:
        """Line length: the local cut works at once, Google's end-of-phrase pause with the next connection
        (the streams reconnect between phrases)."""
        if preset in LIVE_CHUNKS and preset != self.chunk:
            self.chunk = preset
            for st in list(self.streams.values()):
                st.q.put(("renew", None, 0.0))

    def restart(self) -> None:
        """«Перезапустить»: forget the last error and try again with the next utterance."""
        with self._lock:
            self.dead = ""
            self.paused_until = 0.0
            self._blocked.clear()
        self.refresh_label()

    # ---------- shared with the stream threads ----------
    def usable(self) -> bool:
        return not self.dead and time.time() >= self.paused_until and bool(self.keys)

    def current_key(self) -> str:
        with self._lock:
            return self.keys[self.key_index][1] if self.keys else ""

    def setup(self) -> dict:
        codes = [LANG_CODES[l] for l in self.languages if l in LANG_CODES]
        cfg: dict = {"mode": "VERBATIM"}
        if codes and len(codes) < len(LANG_CODES):
            cfg["languageCodes"] = codes  # all three = no hint: Google detects the language itself
        words = [w.strip() for w in re.split(r"[,;\n]", self.terms or "") if w.strip()]
        if words:
            cfg["customVocabulary"] = words[:1000]
        return {"model": f"models/{MODEL}", "generationConfig": {"responseModalities": ["TEXT"]},
                "inputAudioTranscription": cfg,
                "realtimeInputConfig": {"automaticActivityDetection": {
                    "silenceDurationMs": LIVE_CHUNKS.get(self.chunk, LIVE_CHUNKS["balanced"])[2]}}}

    def add_audio(self, seconds: float) -> None:
        self.seconds += seconds

    def emit_result(self, *args) -> None:
        try:
            self.result.emit(*args)
        except RuntimeError:
            pass

    def connected(self, key: str) -> None:
        was = self.paused_until
        with self._lock:
            self._blocked.pop(key_id(key), None)
            self.paused_until = 0.0
        if was:
            try:
                self.recovered.emit()
            except RuntimeError:
                return
        self.refresh_label()

    def report(self, err: LiveError, key: str) -> None:
        log_error(f"Gemini Live: {err.kind}: {err}")
        now = time.time()
        with self._lock:
            if err.kind in ("auth", "limit") and key:
                self._blocked[key_id(key)] = now + (LIMIT_PAUSE_SEC if err.kind == "limit" else 10 ** 9)
                nxt = None
                if self.auto and len(self.keys) > 1:
                    order = list(range(self.key_index + 1, len(self.keys))) + list(range(0, self.key_index))
                    nxt = next((i for i in order if self._blocked.get(key_id(self.keys[i][1]), 0) <= now), None)
                if nxt is not None:
                    self.key_index = nxt
                    switched = nxt
                else:
                    switched = None
                    if err.kind == "auth":
                        self.dead = str(err)
                    else:
                        self.paused_until = now + LIMIT_PAUSE_SEC
            elif err.kind in ("model", "other") and not key:
                switched = None
                self.dead = str(err)
            elif err.kind == "model":
                switched = None
                self.dead = str(err)
            else:
                switched = None
                self.paused_until = now + NETWORK_PAUSE_SEC
        try:
            if switched is not None:
                self.key_switched.emit(switched, err.kind)
            else:
                self.problem.emit(err.kind, str(err))
        except RuntimeError:
            return
        self.refresh_label()

    def label(self) -> tuple[str, bool]:
        if self.dead:
            return "Gemini Live недоступен", True
        if time.time() < self.paused_until:
            return f"Gemini Live на паузе до {time.strftime('%H:%M:%S', time.localtime(self.paused_until))}", True
        name = self.keys[self.key_index][0] if len(self.keys) > 1 else ""
        return f"Gemini · {MODEL_TITLE}" + (f" · {name}" if name else ""), False

    def refresh_label(self) -> None:
        text, busy = self.label()
        if text != self._last_label:
            self._last_label = text
            try:
                self.state.emit(text, busy)
            except RuntimeError:
                pass


def check(key: str, languages: list[str] | None = None) -> tuple[bool, str]:
    """Opens a stream and waits for setupComplete: the key and the model work (no audio is sent)."""
    from websockets.sync.client import connect
    eng = GeminiLive([["", key]], 0, False, languages or ["ru"], "")
    t = time.monotonic()
    try:
        with connect(URL + key.strip(), max_size=None, open_timeout=10, close_timeout=2) as ws:
            ws.send(json.dumps({"setup": eng.setup()}))
            first = json.loads(ws.recv(timeout=10))
            if "setupComplete" in first:
                return True, f"Gemini Live работает · ответ за {time.monotonic() - t:.1f} с"
            return False, f"Неожиданный ответ: {str(first)[:120]}"
    except Exception as e:  # noqa: BLE001
        rcvd = getattr(e, "rcvd", None)
        return False, str(classify(getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or str(e)))
