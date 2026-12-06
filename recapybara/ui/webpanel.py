import json

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

from recapybara.core.paths import resource
from recapybara.ui import theme


class _Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)


class WebPanel(QWebEngineView):
    """A local HTML page (assets/web) driven by JS calls queued until the page is loaded."""

    def __init__(self, page_name: str, parent=None):
        super().__init__(parent)
        self.setPage(_Page(self))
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
