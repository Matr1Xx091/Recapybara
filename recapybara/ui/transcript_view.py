from recapybara.ui.webpanel import WebPanel


class TranscriptView(WebPanel):
    """Live transcript: final lines, grey in-progress lines and formulas rendered with KaTeX.
    Auto-scrolls only while the user is at the bottom."""

    def __init__(self, parent=None):
        super().__init__("transcript.html", parent)

    def add_final(self, uid: int, time_str: str, source: str, text: str) -> None:
        self.call("addFinal", uid, time_str, source, text)

    def update_line(self, uid: int, text: str, original: str) -> None:
        self.call("updateLine", uid, text, original)

    def remove_line(self, uid: int) -> None:
        self.call("removeLine", uid)

    def set_partial(self, time_str: str, source: str, text: str | None) -> None:
        self.call("setPartial", source, time_str, text or "")

    def clear_all(self) -> None:
        self.call("clearAll")

    def mark_forgotten(self, text: str) -> None:
        """Lines so far turn dim, with a divider: the assistant no longer knows them."""
        self.call("markForgotten", text)
