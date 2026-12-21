"""«Тест моделей»: every model gets one real short request at the same time; a row per model shows how long it
took, what it answered and what it cost. Models that turn out to be unavailable are taken out of the lists."""
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)

from recapybara.claude import model_test
from recapybara.ui import icons, theme
from recapybara.ui.controls import StatusDot

KIND_TEXT = {"limit": "лимит", "missing": "недоступна", "auth": "ключ", "network": "нет связи", "error": "ошибка"}


def _secs(v: float) -> str:
    return f"{v:.1f}".replace(".", ",") + " с"


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


class _Row(QFrame):
    def __init__(self, title: str, sub: str, parent=None):
        super().__init__(parent)
        self.setObjectName("mtRow")
        self.setStyleSheet(f"QFrame#mtRow {{ background: {theme.SURFACE_2}; border: 1px solid {theme.BORDER};"
                           " border-radius: 9px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(7)
        self.dot = StatusDot(theme.WARN)
        self.name = QLabel(title)
        self.name.setStyleSheet("font-weight: 600; background: transparent;")
        self.sub = QLabel(sub)
        self.sub.setStyleSheet(f"color: {theme.FAINT}; font-size: 8.5pt; background: transparent;")
        self.time = QLabel("…")
        self.time.setStyleSheet(f"color: {theme.MUTED}; background: {theme.SURFACE_3}; border-radius: 8px;"
                                " padding: 1px 8px; font-size: 9pt;")
        top.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.name)
        top.addWidget(self.sub, 1)
        top.addWidget(self.time)
        lay.addLayout(top)
        self.answer = QLabel("Жду ответа…")
        self.answer.setWordWrap(True)
        self.answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer.setStyleSheet(f"color: {theme.MUTED}; background: transparent;")
        self.answer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.usage = QLabel()
        self.usage.setStyleSheet(f"color: {theme.FAINT}; font-size: 8.5pt; background: transparent;")
        self.usage.hide()
        lay.addWidget(self.answer)
        lay.addWidget(self.usage)

    def set_result(self, r: dict, usage_text: str, removed: bool) -> None:
        ok = r["ok"]
        color = theme.OK if ok else (theme.WARN if r["kind"] in ("limit", "network") else theme.ERROR)
        self.dot.set_color(color)
        self.time.setText(_secs(r["seconds"]))
        self.time.setStyleSheet(f"color: {color}; background: {theme.SURFACE_3}; border-radius: 8px;"
                                " padding: 1px 8px; font-size: 9pt; font-weight: 600;")
        if ok:
            mark = (f"<span style='color:{theme.OK}'>✓ верно</span>" if r.get("correct")
                    else f"<span style='color:{theme.WARN}'>ответ неверный</span>")
            text = r["answer"].replace("\n", " ")
            text = text if len(text) <= 160 else text[:158] + "…"
            if r.get("audio"):  # Whisper on a second of silence: whatever it «heard» is fine, it answered
                text = f"секунда тишины → «{text}»"
            self.answer.setText(f"<span style='color:{theme.TEXT}'>{_esc(text)}</span>"
                                + ("" if r.get("audio") or r.get("live") else f" &nbsp;{mark}"))
        else:
            tag = KIND_TEXT.get(r["kind"], "ошибка")
            extra = " · убрана из списка" if removed else ""
            err = r["error"].replace("\n", " ")
            err = err if len(err) <= 220 else err[:218] + "…"
            self.answer.setText(f"<span style='color:{color}'>{tag}{extra}:</span> {_esc(err)}")
        if r.get("model_id") and r["model_id"] not in self.sub.text():
            self.sub.setText(r["model_id"])
        self.usage.setText(usage_text)
        self.usage.setVisible(bool(usage_text))


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class ModelTestCard(QWidget):
    """Shown in the window's overlay. jobs: [(id, group, title, sub, callable -> result dict)].
    result(id, r) comes for every job; all_done(results) once at the end."""

    closed = Signal()
    result = Signal(str, dict)
    all_done = Signal(dict)
    _ready = Signal(str, dict)

    wide = True  # the overlay gives this card more width

    def __init__(self, jobs: list, parent=None):
        super().__init__(parent)
        self.jobs = jobs
        self.results: dict[str, dict] = {}
        self.rows: dict[str, _Row] = {}
        self.removed: set[str] = set()
        self._ready.connect(self._on_ready)

        title = QLabel("Тест моделей")
        title.setObjectName("h1")
        sub = QLabel(f"Каждой модели сейчас уходит настоящий запрос «{model_test.PROMPT}», моделям распознавания — "
                     "секунда тишины. Видно, кто отвечает, за сколько и что это стоит. Недоступные модели уберутся "
                     "из списков.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)

        self.list = QWidget()
        self.lay = QVBoxLayout(self.list)
        self.lay.setContentsMargins(0, 0, 6, 0)
        self.lay.setSpacing(6)
        group = None
        for jid, grp, name, hint, _fn in jobs:
            if grp != group:
                group = grp
                g = QLabel(grp)
                g.setObjectName("cardTitle")
                g.setContentsMargins(2, 6 if self.rows else 0, 0, 0)
                self.lay.addWidget(g)
            row = _Row(name, hint)
            self.rows[jid] = row
            self.lay.addWidget(row)
        self.lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(self.list)
        scroll.setMinimumHeight(min(420, 70 * len(jobs) + 30))

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setObjectName("muted")
        self.again = QPushButton(" Повторить")
        self.again.setIcon(icons.icon("rotate", theme.TEXT, 15))
        self.again.clicked.connect(self.start)
        done = QPushButton("Готово")
        done.setObjectName("primary")
        done.clicked.connect(self.closed)
        buttons = QHBoxLayout()
        buttons.addWidget(self.summary, 1)
        buttons.addWidget(self.again, 0, Qt.AlignmentFlag.AlignBottom)
        buttons.addWidget(done, 0, Qt.AlignmentFlag.AlignBottom)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addWidget(scroll, 1)
        lay.addLayout(buttons)

    def start(self) -> None:
        self.results.clear()
        self.again.setEnabled(False)
        self.summary.setText(f"Проверяю {len(self.jobs)}…")
        for jid, _g, _n, _h, fn in self.jobs:
            row = self.rows[jid]
            if jid in self.removed:
                continue
            row.dot.set_color(theme.WARN)
            row.time.setText("…")
            row.answer.setText("Жду ответа…")
            row.usage.hide()
            threading.Thread(target=self._run, args=(jid, fn), daemon=True).start()

    def _run(self, jid: str, fn) -> None:
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001 - one broken test must not hang the card
            r = model_test._result(error=str(e) or type(e).__name__)
        try:
            self._ready.emit(jid, r)
        except RuntimeError:  # the card is already closed
            pass

    def mark_removed(self, jid: str) -> None:
        self.removed.add(jid)

    def _on_ready(self, jid: str, r: dict) -> None:
        self.results[jid] = r
        self.result.emit(jid, r)  # the window records usage and decides what to remove (mark_removed)
        u = r.get("usage") or {}
        parts = []
        if u.get("input") or u.get("output"):
            parts.append(f"токены: вход {_num(u.get('input', 0))} · выход {_num(u.get('output', 0))}")
        if u.get("cost"):
            parts.append(f"≈ ${u['cost']:.4f} (по подписке не списывается)")
        if r.get("audio"):
            parts.append("звук: 1 с, Groq засчитывает 10 с")
        self.rows[jid].set_result(r, " · ".join(parts), jid in self.removed)
        todo = [j for j, *_ in self.jobs if j not in self.removed]
        if all(j in self.results for j in todo):
            self._finish()
        else:
            self.summary.setText(f"Готово {len(self.results)} из {len(todo)}…")

    def _finish(self) -> None:
        self.again.setEnabled(True)
        rs = self.results
        ok = {j: r for j, r in rs.items() if r["ok"]}
        names = {jid: name for jid, _g, name, _h, _f in self.jobs}
        text = f"Работают {len(ok)} из {len(rs)}"
        if ok:
            fast = min(ok, key=lambda j: ok[j]["seconds"])
            text += f" · быстрее всех {names[fast]} ({_secs(ok[fast]['seconds'])})"
        gone = [names[j] for j in rs if j in self.removed]
        if gone:
            text += " · убраны из списка: " + ", ".join(gone)
        self.summary.setText(text)
        self.all_done.emit(dict(rs))
