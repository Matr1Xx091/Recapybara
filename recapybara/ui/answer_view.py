from PySide6.QtCore import QTimer

from recapybara.core import pyplot
from recapybara.ui.webpanel import WebPanel


class AnswerView(WebPanel):
    """Markdown + LaTeX (KaTeX) answer panel with pictures (graphics.js). Everything is local, no internet needed."""

    def __init__(self, parent=None):
        super().__init__("answer.html", parent)
        self._md = ""
        self._streaming = False
        # the hint «Спросите…» is shown only while there is nothing else: changing hotkeys, the model or the
        # assistant refreshes its text, and that must never wipe an answer off the panel
        self._empty = True
        self._timer = QTimer(self, singleShot=True, interval=50)
        self._timer.timeout.connect(lambda: self.call("render", self._md, self._streaming, False))
        self._zoom = None
        self._py_keys: set[str] = set()
        self.host_message.connect(self._on_host)
        pyplot.runner().done.connect(self._on_py_done)

    def _on_host(self, m: dict) -> None:
        op = m.get("op")
        if op == "py" and isinstance(m.get("src"), str):
            self._py_keys.add(str(m.get("key", "")))
            pyplot.runner().run(str(m.get("key", "")), m["src"])
        elif op == "jserror":
            from recapybara.core.errlog import log_error
            log_error(f"Окно ответа (JS): {m.get('text', '')}"[:300])
        elif op == "zoom" and isinstance(m.get("figs"), list) and m["figs"]:
            self.open_zoom(m["figs"], int(m.get("index", 0) or 0))

    def open_zoom(self, figs: list, index: int) -> None:
        """The large view (pictures of the answer, or screenshots from the strip)."""
        try:
            from recapybara.ui.zoom_view import ZoomWindow
            if self._zoom is None:
                self._zoom = ZoomWindow(self.window())
            self._zoom.open(figs, index)
        except Exception as e:  # noqa: BLE001 - must not break the answer panel
            from recapybara.core.errlog import log_error
            log_error(f"Крупный просмотр: {type(e).__name__}: {e}")

    def _on_py_done(self, key: str, res: dict) -> None:
        if key in self._py_keys:
            self._py_keys.discard(key)
            self.call("Graphics.pyDone", key, res)

    def set_markdown(self, md: str, streaming: bool = False, to_top: bool = False) -> None:
        self._md, self._streaming, self._empty = md, streaming, False
        if streaming and not to_top:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self.call("render", md, streaming, to_top)

    def message(self, text: str, kind: str = "info") -> None:
        self._timer.stop()
        self._empty = False
        self.call("message", kind, text)

    def append_message(self, text: str, kind: str = "error") -> None:
        self.call("appendMessage", kind, text)

    def thinking(self, text: str) -> None:
        self._timer.stop()
        self._empty = False
        self.call("thinking", text)

    def placeholder(self, html: str, force: bool = False) -> None:
        """force: the panel is cleared on purpose (new session, «Начать заново»)."""
        if not (force or self._empty):
            return
        self._timer.stop()
        self._empty = True
        self._md = ""
        self.call("placeholder", html)
