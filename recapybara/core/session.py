"""Audio capture + VAD + speech recognition for one session, independent from the UI."""
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from recapybara.audio.capture import LOOPBACK, MIC, AudioCapture
from recapybara.claude.formulas import MathFormatter
from recapybara.core.settings import GROQ_CHUNK_MS, Settings
from recapybara.audio.stt import SttEngine
from recapybara.audio.vad import Segmenter
from recapybara.audio.gemini_live import _NULL, GeminiLive

SOURCE_OF = {LOOPBACK: "them", MIC: "me"}
LABELS = {"them": "Они", "me": "Я"}
PREV_MAX_GAP_SEC = 30
PROMPT_MAX_CHARS = 60_000


class Session(QObject):
    level = Signal(str, float)               # kind, level
    source_state = Signal(str, str, str)     # kind, off|on|paused|error, tooltip
    message = Signal(str, str, int)          # text, warn|error|info, timeout ms
    stt_state = Signal(str, bool)            # text, busy
    partial = Signal(str, str, object)       # source, time, text | None
    final = Signal(int, str, str, str)       # id, source, time, text
    formatted = Signal(int, str)             # id, text with LaTeX formulas
    merged = Signal(int, int)                # id, merged into id (a formula split by a pause)
    groq_event = Signal(object)              # Groq spending / limit, see SttEngine.groq_event
    groq_key_switched = Signal(int, str)     # another Groq key took over (index, limit | auth)
    live_key_switched = Signal(int, str)     # Gemini Live: another AI Studio key took over (index, limit | auth)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.paused = False
        self.muted: dict[str, bool] = {LOOPBACK: False, MIC: False}  # per source: its sound is not transcribed
        self.captures: dict[str, AudioCapture] = {}
        self.utterances: list[dict] = []  # id, t, src, text, raw, fmt, merged
        self.cleared: list[dict] = []  # phrases removed by «Очистить»: kept only for the PDF export
        self._by_id: dict[int, dict] = {}
        self._next_id = 1
        self.partials: dict[str, tuple[datetime, str]] = {}
        self.started = datetime.now()
        self._file = None
        # recognition by priority (settings.stt_chain): Gemini Live takes the stream itself, Groq and the PC work
        # through SttEngine; the first one that works right now gets the speech, the others stand by
        self.base_chain = settings.stt_chain()  # the order from the settings
        self.pinned = ""                        # chosen by hand in the session window: goes first while pinned
        self.chain = list(self.base_chain)      # what works now: the pinned one, then the order
        self.live_wanted = "gemini" in self.chain
        self.live: GeminiLive | None = None
        self.stt = SttEngine(settings.whisper_model, settings.languages, math=settings.math_speech,
                             groq_key=settings.groq_api_key, groq_model=settings.groq_model, parent=self)
        self._engine_none = False
        self.stt.mode = self._apply_chain(settings.groq_api_key)
        self._stt_label = ("", False)
        self._label_shown = None
        self._live_usable = None
        self._live_timer = QTimer(self, interval=1000)
        self._live_timer.timeout.connect(self._check_live)
        self.stt.terms = settings.stt_terms
        self.formatter = MathFormatter(self)
        self.formatter.formatted.connect(self._on_formatted)
        self.formatter.merged.connect(self._on_merged)
        self.formatter.prev_provider = self._prev_for
        self.formatter.problem.connect(lambda t: self.message.emit(t, "warn", 12000))
        self.stt.status.connect(lambda t: self._on_stt_label(t, True))
        self.stt.ready.connect(lambda t: self._on_stt_label(t, False))
        self.stt.warning.connect(lambda t: self.message.emit(t, "warn", 12000))
        self.stt.failed.connect(self._on_stt_failed)
        self.stt.result.connect(self._on_result)
        self.stt.groq_event.connect(self.groq_event)
        self.stt.groq_key_switched.connect(self.groq_key_switched)
        self.stt.set_groq_keys(settings.groq_keys, settings.groq_key_active, settings.groq_auto_key)
        self.stt.cloud.connect(self._on_cloud)
        self._cloud = False
        self.segmenters: dict[str, Segmenter] = {}

    def start(self) -> None:
        self.stt.start()
        if self.live_wanted:
            self._ensure_live()
        self.start_captures()
        if self.settings.math_formulas:
            self.formatter.start()

    def stop(self) -> None:
        self.stop_captures()
        self.formatter.stop()
        self._live_timer.stop()
        if self.live:
            self.live.stop()
            self.live = None
        self.stt.stop()
        if self._file:
            path = Path(self._file.name)
            self._file.close()
            self._file = None
            if any(u["fmt"] for u in self.utterances):
                try:
                    path.write_text(self.transcript_text() + "\n", encoding="utf-8")
                except OSError:
                    pass

    # ---------- capture ----------
    def start_captures(self) -> None:
        s = self.settings
        for kind, enabled, device in ((LOOPBACK, s.loopback_enabled, s.loopback_device),
                                      (MIC, s.mic_enabled, s.mic_device)):
            if not enabled:
                self.source_state.emit(kind, "off", "Источник выключен")
                continue
            src = SOURCE_OF[kind]
            seg = Segmenter(on_partial=lambda sid, a, t, s_=src: self.stt.submit_partial(s_, sid, a, t),
                            on_final=lambda sid, a, t, s_=src: self.stt.submit_final(s_, sid, a, t))
            self.segmenters[kind] = seg
            self._chunk(seg)
            cap = AudioCapture(kind, device, sink=_Router(self, src, seg), parent=self)
            cap.paused = self.paused or self.muted[kind]
            cap.level.connect(lambda v, k=kind: self.level.emit(k, v))
            cap.opened.connect(lambda name, k=kind: self.source_state.emit(k, self._state_of(k), name))
            cap.warning.connect(lambda t: self.message.emit(t, "warn", 15000))
            cap.error.connect(lambda t, k=kind: self._on_capture_error(k, t))
            cap.start()
            self.captures[kind] = cap
            if cap.paused:  # a muted or paused source does not open its device, so «opened» will not come
                self.source_state.emit(kind, self._state_of(kind), "")

    def stop_captures(self) -> None:
        for cap in self.captures.values():
            cap.stop()
        self.captures.clear()
        self.segmenters.clear()
        for kind in (LOOPBACK, MIC):
            self.source_state.emit(kind, "off", "")
            self._drop_partial(SOURCE_OF[kind])

    def restart_captures(self) -> None:
        self.stop_captures()
        self.start_captures()

    def _on_capture_error(self, kind: str, text: str) -> None:
        self.source_state.emit(kind, "error", text)
        self._drop_partial(SOURCE_OF[kind])
        self.message.emit(text, "error", 0)

    def _state_of(self, kind: str) -> str:
        return "muted" if self.muted[kind] else "paused" if self.paused else "on"

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        for kind, cap in self.captures.items():
            cap.paused = paused or self.muted[kind]
            self.source_state.emit(kind, self._state_of(kind), "")
        if paused:
            for src in list(self.partials):
                self._drop_partial(src)

    def set_muted(self, kind: str, muted: bool) -> None:
        """Mute one source: its sound is not listened to until unmuted (the other one keeps going)."""
        self.muted[kind] = muted
        cap = self.captures.get(kind)
        if cap is not None:
            cap.paused = self.paused or muted
            self.source_state.emit(kind, self._state_of(kind), "")
        if muted:
            self._drop_partial(SOURCE_OF[kind])

    def set_languages(self, languages: list[str]) -> None:
        self.stt.set_languages(languages)
        if self.live:
            self.live.set_languages(languages, self.stt.terms)

    def _apply_chain(self, key: str) -> str:
        """Sets up SttEngine for the Groq / PC part of the chain; returns its mode (auto | groq | local)."""
        chain = self.chain
        rest = [e for e in chain if e != "gemini"]
        usable = [e for e in rest if e != "groq" or key.strip()]
        self.stt.groq_allowed = "groq" in chain
        # the PC model is loaded in advance only if the PC comes before Gemini Live (or there is no Gemini)
        self.stt.standby = self.live_wanted and ("local" not in chain or chain.index("gemini") < chain.index("local"))
        self._engine_none = False
        if not usable:
            if rest == ["groq"] and not self.live_wanted:
                return "groq"  # only Groq and no key: SttEngine says so
            self._engine_none = True  # only Gemini Live: nothing stands by for its pauses
            self.stt.standby = True
            return "local"
        if usable[0] == "groq":
            return "auto" if "local" in usable else "groq"
        return "local"

    def set_stt_chain(self, chain: list[str], key: str, model: str) -> None:
        self.base_chain = list(chain)
        self._rebuild_chain(key, model)

    def set_pinned(self, engine: str) -> None:
        """A way picked by hand in the session window: the sound goes there while it works (if it cannot, the order
        takes over until it can); "" — back to the order."""
        self.pinned = engine
        self._rebuild_chain(self.stt.groq_key, self.stt.groq_model)

    def _rebuild_chain(self, key: str, model: str) -> None:
        p = self.pinned
        self.chain = ([p] + [e for e in self.base_chain if e != p]) if p else list(self.base_chain)
        self.live_wanted = "gemini" in self.chain
        mode = self._apply_chain(key)
        self.stt.set_groq(mode, key, model)
        if self.live_wanted:
            self._ensure_live()
        elif self.live:
            self.live.stop()
            self.live = None
            self._live_timer.stop()
            for src in list(self.partials):
                self._drop_partial(src)
        self._emit_label()

    # ---------- Gemini Live ----------
    def _ensure_live(self) -> None:
        s = self.settings
        if self.live is None:
            self.live = GeminiLive(s.gemini_keys, s.gemini_key_active, s.gemini_auto_key, s.languages, s.stt_terms,
                                   self, chunk=s.live_chunk)
            for src in ("them", "me"):
                self.live.stream(src)
            self.live.result.connect(self._on_result)
            self.live.state.connect(lambda *_: self._emit_label())
            self.live.problem.connect(self._on_live_problem)
            self.live.key_switched.connect(self.live_key_switched)
            self.live.recovered.connect(
                lambda: self.message.emit("Gemini Live снова распознаёт речь.", "ok", 5000))
        else:
            self.live.set_keys(s.gemini_keys, s.gemini_key_active, s.gemini_auto_key)
        self._live_usable = None
        self._live_timer.start()
        self._emit_label()

    def set_live_keys(self, keys: list, active: int, auto: bool) -> None:
        if self.live:
            self.live.set_keys(keys, active, auto)
            self._emit_label()

    def restart_live(self) -> None:
        if self.live:
            self.live.restart()
            self._emit_label()

    def _fallback_name(self) -> str:
        """Who recognises while Gemini Live is down ("" — nobody: it is the only way switched on)."""
        for e in self.chain:
            if e == "groq" and self.stt.groq_key:
                return "Groq"
            if e == "local":
                return "Whisper на ПК"
        return ""

    def _on_live_problem(self, kind: str, text: str) -> None:
        fallback = self._fallback_name()
        if not fallback:
            if kind in ("auth", "model"):
                self.message.emit(f"Gemini Live: {text} Других способов распознавания не включено: речь не "
                                  "распознаётся.", "error", 0)
            else:
                wait = "минуту" if kind == "limit" else "20 с"
                self.message.emit(f"{text}. Других способов не включено: речь не распознаётся, через {wait} "
                                  "Gemini Live попробую снова.", "warn", 12000)
        elif kind in ("auth", "model"):
            self.message.emit(f"Gemini Live: {text} Пока распознаёт {fallback}.", "error", 0)
        elif kind == "limit":
            self.message.emit(f"{text}. Минуту распознаёт {fallback}, потом снова Gemini Live.", "warn", 12000)
        else:
            self.message.emit(f"{text}. Распознаёт {fallback}, Gemini Live попробую снова через 20 с.", "warn", 12000)
        self._emit_label()

    def _check_live(self) -> None:
        """A pause of Gemini ends by time: show it in the status as soon as it is over."""
        usable = self.live.usable() if self.live else None
        if usable != self._live_usable:
            self._live_usable = usable
            if self.live:
                self.live.refresh_label()
        self._emit_label()  # also a Groq pause that ended: the chain may hand the speech back

    def route(self) -> str:
        """Where the sound goes now: live (Gemini Live) | engine (Groq / the PC) | drop (nothing works)."""
        live_ok = self.live_wanted and self.live is not None and self.live.usable()
        for e in self.chain:
            if e == "gemini":
                if live_ok:
                    return "live"
            elif e == "groq":
                if self.stt._groq_usable():
                    return "engine"
            elif e == "local":
                if self.stt.model is not None or not live_ok:
                    return "engine"  # the PC is always there (while its model loads, Gemini below may bridge)
        return "drop" if self.live_wanted and self._engine_none else "engine"

    def live_active(self) -> bool:
        return self.route() == "live"

    def _on_stt_label(self, text: str, busy: bool) -> None:
        self._stt_label = (text, busy)
        self._emit_label()

    def _emit_label(self) -> None:
        route = self.route()
        live = self.live if self.live_wanted else None
        if route in ("live", "drop") and live is not None:
            text, busy = live.label()
            busy = busy or route == "drop"
        else:
            text, busy = self._stt_label
            if live is not None and not live.usable():
                live_text, _ = live.label()
                text, busy = (f"{text} ({live_text})", busy) if text and "недоступно" not in text \
                    else (live_text, True)
        if text and self.pinned:
            text += " · вручную"
        if text and (text, busy) != self._label_shown:
            self._label_shown = (text, busy)
            self.stt_state.emit(text, busy)

    def set_local_model(self, name: str) -> None:
        self.stt.set_local_model(name)

    def set_live_chunking(self, preset: str) -> None:
        self.settings.live_chunk = preset
        if self.live:
            self.live.set_chunking(preset)

    def set_chunking(self, preset: str) -> None:
        self.settings.groq_chunk = preset
        for seg in self.segmenters.values():
            self._chunk(seg)

    def _on_cloud(self, cloud: bool) -> None:
        self._cloud = cloud
        for seg in self.segmenters.values():
            self._chunk(seg)

    def _chunk(self, seg: Segmenter) -> None:
        if self._cloud:
            seg.set_chunking(*GROQ_CHUNK_MS.get(self.settings.groq_chunk, GROQ_CHUNK_MS["balanced"]))
        else:
            seg.set_chunking(0, 0)

    def set_math(self, speech: bool, formulas: bool, terms: str = "") -> None:
        self.stt.math = speech
        self.stt.terms = terms
        if self.live:
            self.live.set_languages(self.settings.languages, terms)
        if formulas and not self.formatter.enabled:
            self.formatter.start()
        elif not formulas and self.formatter.enabled:
            self.formatter.stop()

    # ---------- recognition ----------
    def _on_stt_failed(self, text: str) -> None:
        self.stt_state.emit("Распознавание недоступно", False)
        self.message.emit(text, "error", 0)

    def _drop_partial(self, src: str) -> None:
        if self.partials.pop(src, None) is not None:
            self.partial.emit(src, "", None)

    def _on_result(self, src: str, seg_id: int, text: str, final: bool, lang: str, started_at: float) -> None:
        start = datetime.fromtimestamp(started_at) if started_at else datetime.now()
        if not final:
            if not self.paused:
                self.partials[src] = (start, text)
                self.partial.emit(src, f"{start:%H:%M:%S}", text)
            return
        had_partial = self.partials.pop(src, None) is not None
        if not text:
            if had_partial:
                self.partial.emit(src, "", None)
            return
        uid = self._next_id
        self._next_id += 1
        live = [u for u in self.utterances if not u["merged"]]
        context = [u["fmt"] or u["text"] for u in live[-2:]]
        u = {"id": uid, "t": start, "src": src, "text": text, "raw": text, "fmt": "", "merged": 0}
        self.utterances.append(u)
        self._by_id[uid] = u
        self.final.emit(uid, src, f"{start:%H:%M:%S}", text)
        self._save_line(start, src, text)
        self.formatter.submit(uid, text, context)

    def _prev_for(self, uid: int) -> tuple | None:
        """The previous not-merged phrase of the same speaker, if it was said shortly before."""
        u = self._by_id.get(uid)
        if not u:
            return None
        for p in reversed(self.utterances):
            if p["id"] < uid and p["src"] == u["src"] and not p["merged"]:
                if (u["t"] - p["t"]).total_seconds() < PREV_MAX_GAP_SEC:
                    return p["id"], p["raw"], p["fmt"] or p["text"]
                return None
        return None

    def _on_formatted(self, uid: int, text: str) -> None:
        u = self._by_id.get(uid)
        if u:
            u["fmt"] = text
            self.formatted.emit(uid, text)

    def _on_merged(self, uid: int, into: int) -> None:
        child, parent = self._by_id.get(uid), self._by_id.get(into)
        if child and parent and not child["merged"]:
            child["merged"] = into
            parent["raw"] += " " + child["raw"]
            self.merged.emit(uid, into)

    def forget(self) -> None:
        """The assistant forgets the transcript so far, but it stays on screen (and in copy / PDF export)."""
        for u in self.utterances:
            u["forgot"] = True

    def clear(self) -> None:
        """Start over: empty transcript, fresh recognition context."""
        for src in list(self.partials):
            self._drop_partial(src)
        self.cleared += [u for u in self.utterances if not u["merged"]]
        self.utterances.clear()
        self._by_id.clear()
        self.formatter.reset()
        self.stt.reset_context()

    def _save_line(self, t: datetime, src: str, text: str) -> None:
        if not self.settings.save_transcript:
            return
        try:
            if self._file is None:
                folder = Path(self.settings.transcript_dir)
                folder.mkdir(parents=True, exist_ok=True)
                self._file = open(folder / f"{self.started:%Y-%m-%d_%H-%M-%S}.txt", "a", encoding="utf-8")
            self._file.write(f"[{t:%H:%M:%S}] {LABELS[src]}: {text}\n")
            self._file.flush()
        except OSError as e:
            self.settings.save_transcript = False
            self.message.emit(f"Не удалось записать транскрипт в файл: {e}", "error", 0)

    def _live(self) -> list[dict]:
        return sorted((u for u in self.utterances if not u["merged"]), key=lambda u: u["t"])

    def transcript_for_prompt(self, minutes: int) -> tuple[str, str]:
        """Returns (transcript, header). minutes = 0 means the whole session."""
        everything = [u for u in self._live() if not u.get("forgot")]
        forgot = len(everything) != len(self._live())
        live = everything
        if minutes:
            cutoff = datetime.now() - timedelta(minutes=minutes)
            live = [u for u in everything if u["t"] >= cutoff]
        lines = [self._line(u) for u in live]
        for s, (t, x) in self.partials.items():
            lines.append(f"[{t:%H:%M:%S}] {LABELS[s]} (ещё говорит, фраза не закончена): {x}")
        text = "\n".join(lines)
        truncated = len(text) > PROMPT_MAX_CHARS
        if truncated:
            text = text[-PROMPT_MAX_CHARS:]
            text = text[text.find("\n") + 1:]
        if not text:
            return "", ""
        whole = not truncated and len(live) == len(everything) and not forgot
        header = f"Запись идёт с {self.started:%H:%M:%S}. " + (
            "Ниже транскрипт всей записи." if whole else
            f"Ниже транскрипт с {text[1:9]}; более ранняя часть записи не включена.")
        return text, header

    @staticmethod
    def _line(u: dict) -> str:
        return f"[{u['t']:%H:%M:%S}] {LABELS[u['src']]}: {u['fmt'] or u['text']}"

    def transcript_text(self) -> str:
        return "\n".join(self._line(u) for u in self._live())

    def transcript_rows(self, old: bool = False) -> list[dict]:
        """For the PDF export: [{t, src, text, old}] in time order. old: also what the assistant forgot and what was
        cleared (old = "forgot" | "cleared" on those rows), else only what it still knows."""
        rows = [(u, "forgot" if u.get("forgot") else "") for u in self._live()]
        rows += [(u, "cleared") for u in self.cleared]
        if not old:
            rows = [(u, o) for u, o in rows if not o]
        rows.sort(key=lambda r: r[0]["t"])
        return [{"t": f"{u['t']:%H:%M:%S}", "src": u["src"], "text": u["fmt"] or u["text"], "old": o} for u, o in rows]

    def transcript_counts(self) -> tuple[int, int]:
        """(phrases the assistant knows, all phrases including forgotten and cleared ones)."""
        live = self._live()
        return sum(1 for u in live if not u.get("forgot")), len(live) + len(self.cleared)


class _Router:
    """The sink of one capture: the sound goes to Gemini Live while it works, else to the phrase segmenter (Groq or
    the PC). Switching resets the side that stops getting sound, so no phrase is cut in two."""

    def __init__(self, session: Session, src: str, seg: Segmenter):
        self.session, self.src, self.seg = session, src, seg
        self.on_live = "engine"  # where the sound went last: live | engine | drop

    def _target(self):
        live = self.session.live
        route = self.session.route()
        if route == "live" and live is None:
            route = "engine"
        if route != self.on_live:
            if self.on_live == "engine":
                self.seg.flush()  # the phrase being spoken is still recognised
            elif self.on_live == "live" and live is not None:
                live.stream(self.src).finish()  # the phrase being spoken still becomes a line
            self.on_live = route
        return live.stream(self.src) if route == "live" else self.seg if route == "engine" else _NULL

    def feed(self, samples) -> None:
        self._target().feed(samples)

    def idle(self, ms: int) -> None:
        self._target().idle(ms)

    def reset(self) -> None:
        self.seg.reset()
        live = self.session.live
        if live is not None:
            live.stream(self.src).reset()
