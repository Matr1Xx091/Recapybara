"""Small Win32/DWM helpers so the window blends into Windows 10/11."""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from recapybara.ui import theme

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
SW_SHOWNOACTIVATE = 4
SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x2, 0x1, 0x10
HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2

try:  # explicit types: without them -1 (HWND_TOPMOST) is passed as a 32-bit int and ignored on 64-bit Windows
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _SetWindowPos = _user32.SetWindowPos
    _SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wintypes.UINT]
    _SetWindowPos.restype = wintypes.BOOL
except (AttributeError, OSError):
    _SetWindowPos = None


def _set_pos(hwnd: int, after: int, flags: int) -> None:
    if _SetWindowPos:
        _SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(after), 0, 0, 0, 0, flags)


def _colorref(hex_color: str) -> int:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


def _set_attr(hwnd: int, attr: int, value: int) -> None:
    v = ctypes.c_int(value)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(v), ctypes.sizeof(v))


def style_window(w: QWidget) -> None:
    """Dark native title bar in the app colors, rounded corners on Windows 11."""
    try:
        hwnd = int(w.winId())
        _set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
        _set_attr(hwnd, DWMWA_CAPTION_COLOR, _colorref(theme.BG))
        _set_attr(hwnd, DWMWA_TEXT_COLOR, _colorref(theme.TEXT))
        _set_attr(hwnd, DWMWA_BORDER_COLOR, _colorref(theme.BORDER))
        _set_attr(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, 2)
    except (AttributeError, OSError):
        pass


def set_rounded(w: QWidget, rounded: bool) -> None:
    """Windows 11 corners: rounded for a free window, square when it is pressed against the screen edge."""
    try:
        _set_attr(int(w.winId()), DWMWA_WINDOW_CORNER_PREFERENCE, 2 if rounded else 1)
    except (AttributeError, OSError):
        pass


def exclude_from_capture(w: QWidget, excluded: bool) -> None:
    try:
        ctypes.windll.user32.SetWindowDisplayAffinity(int(w.winId()), WDA_EXCLUDEFROMCAPTURE if excluded else WDA_NONE)
    except (AttributeError, OSError):
        pass


def set_topmost(w: QWidget, on: bool) -> None:
    """Always-on-top without re-creating the native window (Qt window flags would)."""
    try:
        _set_pos(int(w.winId()), HWND_TOPMOST if on else HWND_NOTOPMOST, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    except (AttributeError, OSError):
        pass


GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x00000080, 0x00040000
SW_HIDE, SW_SHOWNA = 0, 8


def set_taskbar_hidden(w: QWidget, hidden: bool) -> None:
    """No taskbar button (and no Alt+Tab entry) while the window is open: a tool-window style.
    Windows re-reads the style only when the window is shown again, so a visible window is re-shown."""
    try:
        user32 = ctypes.windll.user32
        get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get.restype = ctypes.c_ssize_t
        get.argtypes = [wintypes.HWND, ctypes.c_int]
        put.restype = ctypes.c_ssize_t
        put.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        hwnd = wintypes.HWND(int(w.winId()))
        style = get(hwnd, GWL_EXSTYLE)
        new = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW if hidden else (style & ~WS_EX_TOOLWINDOW)
        if new == style:
            return
        visible = bool(user32.IsWindowVisible(hwnd))
        if visible:
            user32.ShowWindow(hwnd, SW_HIDE)
        put(hwnd, GWL_EXSTYLE, new)
        if visible:
            user32.ShowWindow(hwnd, SW_SHOWNA)
    except (AttributeError, OSError):
        pass


def show_without_focus(w: QWidget) -> None:
    """Brings the window up (also from minimized/hidden) without taking focus from the meeting app."""
    try:
        if not w.isVisible():
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            w.show()
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        hwnd = int(w.winId())
        ctypes.windll.user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        _set_pos(hwnd, HWND_TOP, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    except (AttributeError, OSError):
        w.showNormal()
