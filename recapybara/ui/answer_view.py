from PySide6.QtCore import QTimer

from recapybara.ui.webpanel import WebPanel


class AnswerView(WebPanel):
    """Markdown + LaTeX (KaTeX) answer panel. Everything is local, no internet needed."""

    def __init__(self, parent=None):
        super().__init__("answer.html", parent)
        self._md = ""
        self._streaming = False
        self._timer = QTimer(self, singleShot=True, interval=50)
        self._timer.timeout.connect(lambda: self.call("render", self._md, self._streaming, False))

    def set_markdown(self, md: str, streaming: bool = False, to_top: bool = False) -> None:
        self._md, self._streaming = md, streaming
        if streaming and not to_top:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self.call("render", md, streaming, to_top)

    def message(self, text: str, kind: str = "info") -> None:
        self._timer.stop()
        self.call("message", kind, text)

    def append_message(self, text: str, kind: str = "error") -> None:
        self.call("appendMessage", kind, text)

    def thinking(self, text: str) -> None:
        self._timer.stop()
        self.call("thinking", text)

    def placeholder(self, html: str) -> None:
        self._timer.stop()
        self.call("placeholder", html)
