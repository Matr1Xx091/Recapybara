import json

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

from recapybara.core.paths import resource
from recapybara.ui import theme

HOST_PREFIX = "\u001eRECAPY"  # console lines from graphics.js / zoom.html meant for the program


class _Page(QWebEnginePage):
    message = Signal(dict)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def javaScriptConsoleMessage(self, level, text, line, source):
        if text.startswith(HOST_PREFIX):
            try:
                data = json.loads(text[len(HOST_PREFIX):])
            except ValueError:
                return
            if isinstance(data, dict):
                self.message.emit(data)


class WebPanel(QWebEngineView):
    """A local HTML page (assets/web) driven by JS calls queued until the page is loaded."""
    host_message = Signal(dict)  # {"op": ...} sent by the page

    def __init__(self, page_name: str, parent=None):
        super().__init__(parent)
        self.setPage(_Page(self))
        self.page().message.connect(self.host_message)
        self.page().setBackgroundColor(QColor(theme.SURFACE))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        s = self.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self._ready = False
        self._queue: list[str] = []
        self.loadFinished.connect(self._on_loaded)
        self.setUrl(QUrl.fromLocalFile(str(resource("assets", "web", page_name))))

    def _on_loaded(self, _ok: bool) -> None:
        self._ready = True
        for js in self._queue:
            self.page().runJavaScript(js)
        self._queue.clear()

    def call(self, fn: str, *args) -> None:
        js = f"{fn}({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"
        if self._ready:
            self.page().runJavaScript(js)
        else:
            self._queue.append(js)
