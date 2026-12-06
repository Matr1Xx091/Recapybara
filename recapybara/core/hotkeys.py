import ctypes
import threading
from ctypes import wintypes

from PySide6.QtCore import QThread, Signal

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "meta": MOD_WIN, "win": MOD_WIN}
NAMED_KEYS = {
    "space": 0x20, "tab": 0x09, "return": 0x0D, "enter": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "ins": 0x2D, "insert": 0x2D, "del": 0x2E, "delete": 0x2E, "home": 0x24,
    "end": 0x23, "pgup": 0x21, "pageup": 0x21, "pgdown": 0x22, "pagedown": 0x22, "left": 0x25,
    "up": 0x26, "right": 0x27, "down": 0x28, "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB,
    "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
}


def parse(seq: str) -> tuple[int, int] | None:
    """'Ctrl+Shift+Space' -> (modifiers, virtual key)."""
    if not seq:
        return None
    parts = seq.split("+")
    if parts[-1] == "" and len(parts) > 1:
        parts = parts[:-2] + ["+"]
    mods, key = 0, None
    for p in parts:
        low = p.strip().lower()
        if low in MODIFIERS:
            mods |= MODIFIERS[low]
        elif len(low) == 1 and (low.isalnum()):
            key = ord(low.upper())
        elif low in NAMED_KEYS:
            key = NAMED_KEYS[low]
        elif low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
            key = 0x70 + int(low[1:]) - 1
        else:
            return None
    return (mods, key) if key is not None else None


class GlobalHotkeys(QThread):
    triggered = Signal(str)
    failed = Signal(list)

    def __init__(self, mapping: dict[str, str], parent=None):
        super().__init__(parent)
        self.mapping = dict(mapping)
        self._tid = 0
        self._ready = threading.Event()

    def run(self) -> None:
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._tid = kernel32.GetCurrentThreadId()
        self._ready.set()
        ids: dict[int, str] = {}
        bad = []
        for i, (name, seq) in enumerate(self.mapping.items(), start=1):
            parsed = parse(seq)
            if parsed and user32.RegisterHotKey(None, i, parsed[0] | MOD_NOREPEAT, parsed[1]):
                ids[i] = name
            elif seq:
                bad.append(seq)
        if bad:
            self.failed.emit(bad)
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in ids:
                self.triggered.emit(ids[msg.wParam])
        for i in ids:
            user32.UnregisterHotKey(None, i)

    def stop(self) -> None:
        if self.isRunning():
            self._ready.wait(2)
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self.wait(2000)
