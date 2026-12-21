"""An answer -> sharp PNG pictures for Telegram: a hidden web view draws export.html as a phone-width card (the same
look as the PDF: KaTeX formulas, tables, pictures from Python code), then the picture is cut into phone-sized
pages between lines of text."""
import json

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QImage
from PySide6.QtWebEngineWidgets import QWebEngineView

from recapybara.core.paths import resource

CSS_WIDTH = 520       # like a phone screen: letters stay large after Telegram scales the picture
ZOOM = 2.0            # drawn twice as large: sharp formulas
OUT_WIDTH = 1080      # pixels of the sent picture
PAGE_RATIO = 1.9      # a page at most this many times taller than wide (fits a phone screen)
MAX_VIEW = 15000      # Chromium draws at most ≈16k pixels in one go


def png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def slice_page(img: QImage) -> list[QImage]:
    """Cuts a tall picture into pages, each cut on a blank row (between lines, never through a formula)."""
    w, h = img.width(), img.height()
    page = int(w * PAGE_RATIO)
    if h <= page * 1.15:
        return [img]
    rgb = img.convertToFormat(QImage.Format.Format_Grayscale8)
    arr = np.frombuffer(rgb.constBits(), np.uint8).reshape(h, rgb.bytesPerLine())[:, :w]
    margin = int(w * 0.03)
    blank = (arr[:, margin:w - margin] > 238).all(axis=1)
    out, top = [], 0
    while h - top > page * 1.15:
        cut = top + page
        lo = top + int(page * 0.55)
        k = cut
        while k > lo and not (blank[k] and blank[k - 1] and blank[k - 2]):
            k -= 1
        cut = k if k > lo else top + page
        out.append(img.copy(0, top, w, cut - top))
        top = cut
        while top < h - 1 and blank[top]:  # the next page starts at its first line, a small gap above
            top += 1
        top = max(cut, top - int(w * 0.03))
    out.append(img.copy(0, top, w, h - top))
    return out


class AnswerRenderer(QObject):
    """render(data, cb): data = export.html document dict; cb(list[bytes]) gets PNG pages ([] if it failed)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view: QWebEngineView | None = None
        self._loaded = False
        self.jobs: list[tuple[dict, object]] = []
        self._polls = 0
        self._zoom = ZOOM
        self._watchdog = QTimer(self, singleShot=True, interval=25_000)
        self._watchdog.timeout.connect(lambda: self._finish([]))

    def render(self, data: dict, cb) -> None:
        self.jobs.append((data, cb))
        if len(self.jobs) == 1:
            self._start()

    def _start(self) -> None:
        if self.view is None:
            self.view = QWebEngineView()
            self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self.view.page().setBackgroundColor(Qt.GlobalColor.white)
            self.view.loadFinished.connect(self._on_loaded)
            self.view.show()
            self.view.load(QUrl.fromLocalFile(str(resource("assets", "web", "export.html"))))
            self._watchdog.start()
            return
        if self._loaded:
            self._next()

    def _on_loaded(self, ok: bool) -> None:
        self._loaded = ok
        if not ok:
            self._finish([])
            return
        self._next()

    def _next(self) -> None:
        if not self.jobs:
            return
        self._watchdog.start()
        self._zoom = ZOOM
        self.view.setZoomFactor(self._zoom)
        self.view.resize(int(CSS_WIDTH * self._zoom), 600)
        from recapybara.core import pyplot
        py = json.dumps(pyplot.runner().preload(), ensure_ascii=False)
        data = dict(self.jobs[0][0], card=True)
        self._polls = 0
        self.view.page().runJavaScript(f"window.__py = {py}; window.renderDoc({json.dumps(data, ensure_ascii=False)})",
                                       0, lambda _r: QTimer.singleShot(120, self._wait_ready))

    def _wait_ready(self) -> None:
        self._polls += 1
        self.view.page().runJavaScript("window.__ready === true", 0, self._ready_answer)

    def _ready_answer(self, ready) -> None:
        if ready or self._polls > 25:
            self.view.page().runJavaScript(
                "Math.ceil(document.getElementById('doc').getBoundingClientRect().bottom + "
                "parseFloat(getComputedStyle(document.body).paddingBottom) + 4)", 0, self._measured)
        else:
            QTimer.singleShot(100, self._wait_ready)

    def _measured(self, h) -> None:
        h = int(h or 400)
        zoom = min(ZOOM, MAX_VIEW / max(1, h))
        if zoom != self._zoom:  # a very long answer: drawn smaller so it fits in one go
            self._zoom = zoom
            self.view.setZoomFactor(zoom)
        self.view.resize(int(CSS_WIDTH * self._zoom), int(h * self._zoom))
        QTimer.singleShot(450, self._grab)

    def _grab(self) -> None:
        img = self.view.grab().toImage()
        if img.isNull() or img.width() < 10:
            self._finish([])
            return
        img = img.convertToFormat(QImage.Format.Format_RGB32)
        if img.width() != OUT_WIDTH:
            img = img.scaledToWidth(OUT_WIDTH, Qt.TransformationMode.SmoothTransformation)
        self._finish([png_bytes(p) for p in slice_page(img)])

    def _finish(self, pngs: list) -> None:
        self._watchdog.stop()
        if not self.jobs:
            return
        _data, cb = self.jobs.pop(0)
        try:
            cb(pngs)
        except Exception as e:  # noqa: BLE001 - one failed answer must not stop the queue
            from recapybara.core.errlog import log_error
            log_error(f"Telegram: картинка ответа: {type(e).__name__}: {e}")
        if not pngs and self.view is not None and not self._loaded:
            self.view.deleteLater()
            self.view = None
        if self.jobs:
            QTimer.singleShot(0, self._start)
