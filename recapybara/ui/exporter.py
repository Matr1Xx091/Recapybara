"""Answers -> PDF: a hidden web page renders export.html (Markdown + KaTeX, print styles) and prints it."""
import json
import os
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QMarginsF, QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QPageLayout, QPageSize
from PySide6.QtWebEngineCore import QWebEnginePage

from recapybara.core.paths import resource

KIND_NAMES = {"По речи": "Ответ по речи", "По экрану": "Ответ по экрану", "Речь + экран": "Ответ по речи и экрану",
              "Вопрос": "Ответ на вопрос"}


def safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", text).strip(" .")
    text = re.sub(r"\s+", " ", text)
    return (text[:limit].rstrip(" .") or "ответ")


def entry_data(n: int, e: dict) -> dict:
    return {"n": n, "kind": KIND_NAMES.get(e["title"], e["title"]), "time": e["time"],
            "seconds": f"{e['seconds']:.1f}".replace(".", ",") if e.get("seconds") else "",
            "note": e.get("note", ""), "md": e.get("md", ""), "error": e.get("error", ""), "old": e.get("old", "")}


def _plain(text: str) -> str:
    """A readable one-line name: formulas keep their letters ($u_x$ -> u_x) only in a short question."""
    text = re.sub(r"\$\$[\s\S]*?\$\$", " ", text)
    text = re.sub(r"\$([^$]{1,12})\$", r"\1", text)  # short inline formula: keep it
    text = re.sub(r"\$[^$]*\$", " ", text)  # long one: drop
    text = re.sub(r"[*#>`\\{}|]+", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .,:;—-")


def entry_file_name(n: int, e: dict) -> str:
    first = _plain(e.get("note") or "")
    if len(first) < 3:
        lines = [l for l in (e.get("md") or "").splitlines() if l.strip()]
        first = _plain(lines[0]) if lines else ""
    if len(first) < 3:
        first = KIND_NAMES.get(e["title"], "Ответ")
    return f"{n:02d} · {e['time'].replace(':', '-')} · {safe_name(first, 50)}.pdf"


class PdfExporter(QObject):
    """Runs jobs [(path, document data)] one after another. finished(paths) or failed(message)."""

    finished = Signal(list)
    failed = Signal(str)
    progress = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.page: QWebEnginePage | None = None
        self.jobs: list[tuple[Path, dict]] = []
        self.done: list[str] = []
        self.total = 0
        self._polls = 0

    def run(self, jobs: list[tuple[Path, dict]]) -> None:
        # Chromium's printToPdf wants a clean absolute path (no "..")
        self.jobs = [(Path(os.path.abspath(p)), d) for p, d in jobs]
        self.done, self.total = [], len(jobs)
        self.page = QWebEnginePage(self)
        self.page.pdfPrintingFinished.connect(self._printed)
        self.page.loadFinished.connect(self._loaded)
        self.page.load(QUrl.fromLocalFile(str(resource("assets", "web", "export.html"))))

    def _loaded(self, ok: bool) -> None:
        if not ok:
            self._fail("Не удалось открыть шаблон PDF.")
            return
        self._next()

    def _next(self) -> None:
        if not self.jobs:
            paths, self.done = self.done, []
            self._cleanup()
            self.finished.emit(paths)
            return
        self.progress.emit(self.total - len(self.jobs) + 1, self.total)
        _path, data = self.jobs[0]
        self._polls = 0
        from recapybara.core import pyplot
        py = json.dumps(pyplot.runner().preload(), ensure_ascii=False)  # pictures from Python code, already drawn
        self.page.runJavaScript(f"window.__py = {py}; window.renderDoc({json.dumps(data, ensure_ascii=False)})", 0,
                                lambda _r: QTimer.singleShot(100, self._wait_ready))

    def _wait_ready(self) -> None:
        self._polls += 1
        self.page.runJavaScript("window.__ready === true", 0, self._ready_answer)

    def _ready_answer(self, ready) -> None:
        # an off-screen page loads the KaTeX fonts only while printing, so "ready" may never come: after ~1 s
        # print anyway (the PDF still gets the right fonts, checked)
        if ready or self._polls > 10:
            path = self.jobs[0][0]
            path.parent.mkdir(parents=True, exist_ok=True)
            layout = QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                                 QMarginsF(15, 16, 15, 18), QPageLayout.Unit.Millimeter)
            self.page.printToPdf(str(path), layout)
        else:
            QTimer.singleShot(100, self._wait_ready)

    def _printed(self, path: str, ok: bool) -> None:
        if not ok:
            self._fail(f"Не удалось сохранить PDF: {path}")
            return
        self.done.append(path)
        self.jobs.pop(0)
        self._next()

    def _fail(self, msg: str) -> None:
        self.jobs = []
        self._cleanup()
        self.failed.emit(msg)

    def _cleanup(self) -> None:
        if self.page:
            self.page.deleteLater()
            self.page = None


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


def transcript_block(rows: list[dict]) -> dict:
    """rows: [{t, src, text}] -> the transcript part of a document, with a short summary line."""
    rows = [dict(r, text=re.sub(r"\$\$([\s\S]+?)\$\$", r"$\1$", r["text"])) for r in rows]  # inline in a line
    them = sum(1 for r in rows if r["src"] == "them")
    span = f"{rows[0]['t'][:5]}–{rows[-1]['t'][:5]}" if rows else ""
    old = sum(1 for r in rows if r.get("old"))
    info = " · ".join(x for x in (span, _plural(len(rows), "фраза", "фразы", "фраз"),
                                  f"«Они» {them}, «Я» {len(rows) - them}",
                                  f"забытых и очищенных {old} (помечены)" if old else "") if x)
    return {"rows": rows, "info": info}


def transcript_document(rows: list[dict], session_started: str) -> dict:
    when = datetime.now().strftime("%d.%m.%Y %H:%M")
    return {"title": "Транскрипт сессии", "subtitle": f"Recapybara 2.2 · сессия от {session_started}",
            "icon": "../icon.png", "pageBreaks": False, "justify": False, "entries": [],
            "transcript": transcript_block(rows), "transcriptOnly": True,
            "footer": f"Экспортировано из Recapybara 2.2 {when}"}


def document(entries: list[tuple[int, dict]], session_started: str, page_breaks: bool, justify: bool = True,
             transcript: list[dict] | None = None) -> dict:
    when = datetime.now().strftime("%d.%m.%Y %H:%M")
    if len(entries) == 1:
        e = entries[0][1]
        title = e.get("note") or KIND_NAMES.get(e["title"], "Ответ")
        title = title if len(title) <= 90 else title[:88].rstrip() + "…"
        model = f" · {e['model']}" if e.get("model") else ""
        subtitle = f"Recapybara 2.2 · ответ от {e['time']}{model} · сессия от {session_started}"
    else:
        n = len(entries)
        word = "ответ" if n % 10 == 1 and n % 100 != 11 else "ответа" if 2 <= n % 10 <= 4 and not \
            12 <= n % 100 <= 14 else "ответов"
        title = "Ответы за сессию"
        subtitle = f"Recapybara 2.2 · сессия от {session_started} · {n} {word}"
    if transcript:
        subtitle += " · с транскриптом"
    return {"title": title, "subtitle": subtitle, "icon": "../icon.png", "pageBreaks": page_breaks, "justify": justify,
            "footer": f"Экспортировано из Recapybara 2.2 {when}",
            "entries": [entry_data(n, e) for n, e in entries],
            "transcript": transcript_block(transcript) if transcript else None}
