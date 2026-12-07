"""A picture from the answer opened large: a big window in the middle of the screen with hover readouts (zoom.html).
A click anywhere outside it (or Esc) closes it."""
import base64
from datetime import datetime

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtWidgets import QFileDialog, QVBoxLayout, QWidget

from recapybara.core import pyplot
from recapybara.core.paths import app_root
from recapybara.ui import winstyle
from recapybara.ui.webpanel import WebPanel


class ZoomWindow(QWidget):
    def __init__(self, anchor: QWidget):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.anchor = anchor
        # opaque on purpose: a see-through window with a web view is often not drawn at all on Windows
        self.setStyleSheet("background: #090b0f;")
        self.setWindowTitle("Рисунок")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = WebPanel("zoom.html", self)
        self.view.page().setBackgroundColor(QColor("#090b0f"))
        lay.addWidget(self.view)
        self.view.host_message.connect(self._on_host)
        self._dialog = False  # the save dialog takes the focus, that is not "clicked outside"

    def open(self, figs: list, index: int) -> None:
        runner = pyplot.runner()
        for f in figs:
            if f.get("type") == "py":  # pictures already drawn by the program
                res = runner.cache.get(runner.digest(f.get("src", ""))) or {}
                f["images"], f["error"] = res.get("images", []), res.get("error", "")
        screen = (self.anchor.screen() if self.anchor else None) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        w, h = int(area.width() * 0.86), int(area.height() * 0.88)
        self.setGeometry(area.x() + (area.width() - w) // 2, area.y() + (area.height() - h) // 2, w, h)
        self.view.call("openFigs", figs, index)
        self.showNormal()
        winstyle.set_rounded(self, True)
        self.raise_()
        self.activateWindow()
        winstyle.set_topmost(self, True)  # above the main window, which may itself be always on top
        self.view.setFocus()

    def _on_host(self, m: dict) -> None:
        op = m.get("op")
        if op == "close":
            self.view.call("closeView")
            QTimer.singleShot(120, self.hide)
        elif op in ("copy", "save"):
            img = self._picture(m)
            if img is None:
                return
            if op == "copy":
                QGuiApplication.clipboard().setImage(img)
                self.view.call("toast", "Картинка скопирована")
            else:
                self._save(img, str(m.get("name") or "Рисунок"))

    def _picture(self, m: dict) -> QImage | None:
        if m.get("png"):
            img = QImage()
            img.loadFromData(base64.b64decode(m["png"]))  # PNG from Python, JPEG for a screenshot
            return img if not img.isNull() else None
        r = m.get("rect")
        if not (isinstance(r, list) and len(r) == 4):
            return None
        return self.view.grab(QRect(*[int(v) for v in r])).toImage()

    def _save(self, img: QImage, name: str) -> None:
        safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip()[:60] or "Рисунок"
        folder = app_root() / "exports"
        folder.mkdir(parents=True, exist_ok=True)
        default = folder / f"{safe} {datetime.now():%Y-%m-%d %H-%M-%S}.png"
        winstyle.set_topmost(self, False)  # the dialog must be above
        self._dialog = True
        try:
            path, _ = QFileDialog.getSaveFileName(self, "Сохранить рисунок", str(default), "PNG (*.png)")
        finally:
            self._dialog = False
        winstyle.set_topmost(self, True)
        self.activateWindow()
        if path:
            if not path.lower().endswith(".png"):
                path += ".png"
            ok = img.save(path, "PNG")
            self.view.call("toast", "Сохранено" if ok else "Не удалось сохранить")

    def changeEvent(self, e) -> None:
        # a click outside the window (on the answer, the desktop, another program) closes it
        if e.type() == QEvent.Type.ActivationChange and not self.isActiveWindow() and self.isVisible()                 and not self._dialog:
            QTimer.singleShot(0, lambda: self.isVisible() and not self.isActiveWindow() and not self._dialog
                              and self._on_host({"op": "close"}))
        super().changeEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self._on_host({"op": "close"})
        else:
            super().keyPressEvent(e)

