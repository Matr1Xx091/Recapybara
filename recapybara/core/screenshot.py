import ctypes
from ctypes import wintypes
from pathlib import Path

import mss
from PIL import Image

MAX_WIDTH = 1600


def _cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def grab(max_width: int = MAX_WIDTH) -> Image.Image:
    """Captures the monitor under the mouse cursor."""
    with (getattr(mss, "MSS", None) or mss.mss)() as sct:
        monitors = sct.monitors[1:] or sct.monitors
        x, y = _cursor_pos()
        mon = next((m for m in monitors
                    if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]),
                   monitors[0])
        shot = sct.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)), Image.LANCZOS)
    return img


def save(img: Image.Image, folder: Path) -> Path:
    path = Path(folder) / "screen.jpg"
    img.save(path, "JPEG", quality=85)
    return path
