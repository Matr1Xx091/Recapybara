"""Audio capture + VAD + speech recognition for one session, independent from the UI."""
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from recapybara.audio.capture import LOOPBACK, MIC, AudioCapture
from recapybara.claude.formulas import MathFormatter
from recapybara.core.settings import GROQ_CHUNK_MS, Settings
from recapybara.audio.stt import SttEngine
from recapybara.audio.vad import Segmenter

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
        self.stt = SttEngine(settings.whisper_model, settings.languages, math=settings.math_speech,
                             mode=settings.stt_mode, groq_key=settings.groq_api_key,
                             groq_model=settings.groq_model, parent=self)
        self.stt.terms = settings.stt_terms
        self.formatter = MathFormatter(self)
        self.formatter.formatted.connect(self._on_formatted)
        self.formatter.merged.connect(self._on_merged)
        self.formatter.prev_provider = self._prev_for
        self.formatter.problem.connect(lambda t: self.message.emit(t, "warn", 12000))
        self.stt.status.connect(lambda t: self.stt_state.emit(t, True))
        self.stt.ready.connect(lambda t: self.stt_state.emit(t, False))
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
        self.start_captures()
        if self.settings.math_formulas:
            self.formatter.start()

    def stop(self) -> None:
        self.stop_captures()
        self.formatter.stop()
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
            cap = AudioCapture(kind, device, sink=seg, parent=self)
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

    def set_stt_mode(self, mode: str, key: str, model: str) -> None:
        self.stt.set_groq(mode, key, model)

    def set_local_model(self, name: str) -> None:
        self.stt.set_local_model(name)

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
