BG = "#111318"
SURFACE = "#171a20"
SURFACE_2 = "#1e222a"
SURFACE_3 = "#262b35"
BORDER = "#2a2f39"
BORDER_STRONG = "#3a4150"
TEXT = "#e8eaee"
MUTED = "#8b93a1"
FAINT = "#5d6472"
ACCENT = "#7c8cff"
ACCENT_HOVER = "#97a4ff"
ACCENT_SOFT = "#262c4d"
THEM_COLOR = "#5cc8ff"
ME_COLOR = "#ffb35c"
WARN = "#ffcc66"
ERROR = "#ff7b7b"
OK = "#5fe0a0"

FONT = '"Segoe UI Variable Text", "Segoe UI"'

STYLESHEET = f"""
* {{ outline: none; }}
QWidget {{ color: {TEXT}; font-family: {FONT}; font-size: 10pt; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QToolTip {{ background: {SURFACE_3}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 5px 8px;
            border-radius: 6px; }}

QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; }}
QLabel#cardTitle {{ font-size: 10.5pt; font-weight: 600; }}
QLabel#cardHint, QLabel#muted {{ color: {MUTED}; }}
QLabel#faint {{ color: {FAINT}; font-size: 9pt; }}
QLabel#warn {{ color: {WARN}; }}
QLabel#error {{ color: {ERROR}; }}
QLabel#ok {{ color: {OK}; }}
QLabel#h1 {{ font-size: 16pt; font-weight: 600; }}
QLabel#kbd {{ color: {MUTED}; font-size: 8pt; background: {SURFACE_3}; border-radius: 4px; padding: 1px 5px; }}
QLabel#banner {{ border-radius: 8px; padding: 7px 10px; background: {SURFACE_2}; border: 1px solid {BORDER}; }}
QLabel#banner[kind="warn"] {{ color: {WARN}; border-color: #5a4a26; background: #241f14; }}
QLabel#banner[kind="error"] {{ color: {ERROR}; border-color: #5c2c2c; background: #251616; }}
QLabel#banner[kind="info"] {{ color: {MUTED}; }}

QPushButton {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 12px; }}
QPushButton:hover {{ background: {SURFACE_3}; border-color: {BORDER_STRONG}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: {FAINT}; background: {SURFACE}; border-color: {SURFACE_2}; }}
QPushButton#primary {{ background: {ACCENT}; color: #0c0f22; border: none; font-weight: 600; font-size: 11pt;
                       padding: 11px 18px; border-radius: 10px; }}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#ask {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; padding: 0; }}
QPushButton#ask:hover {{ background: {ACCENT_SOFT}; border-color: {ACCENT}; }}
QPushButton#ask:pressed {{ background: #303866; }}
QPushButton#seg {{ background: transparent; border: none; border-radius: 6px; padding: 5px 10px; color: {MUTED}; }}
QPushButton#seg:hover {{ color: {TEXT}; background: {SURFACE_3}; }}
QPushButton#seg:checked {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
QFrame#segFrame {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#segFrame:disabled {{ background: {SURFACE}; border-color: {SURFACE_2}; }}
QPushButton#seg:disabled, QPushButton#seg:disabled:hover {{ color: #444a57; background: transparent; }}
QPushButton#seg:checked:disabled {{ background: {SURFACE_2}; color: {FAINT}; }}
QLabel:disabled, QLabel#muted:disabled, QLabel#faint:disabled {{ color: #444a57; }}
QLineEdit:disabled, QPlainTextEdit:disabled, QKeySequenceEdit:disabled, QSpinBox:disabled {{
    color: {FAINT}; background: {SURFACE}; border-color: {SURFACE_2}; }}
QComboBox:disabled {{ background: {SURFACE}; border-color: {SURFACE_2}; }}
QSlider::sub-page:horizontal:disabled {{ background: {BORDER_STRONG}; }}
QSlider::handle:horizontal:disabled {{ background: {FAINT}; }}

QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 5px; }}
QToolButton:hover {{ background: {SURFACE_3}; border-color: {BORDER}; }}
QToolButton:pressed {{ background: {BORDER}; }}
QToolButton:checked {{ background: {ACCENT_SOFT}; border-color: #3b4580; }}
QToolButton:disabled {{ background: transparent; }}
QToolButton#danger:hover {{ background: #3a1e22; border-color: #5c2c2c; }}

QComboBox, QLineEdit, QSpinBox, QPlainTextEdit, QKeySequenceEdit {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 5px 8px;
    selection-background-color: {ACCENT}; selection-color: #0c0f22; }}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QPlainTextEdit:hover {{ border-color: {BORDER_STRONG}; }}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
QComboBox:disabled {{ color: {FAINT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; border-radius: 8px;
                               padding: 4px; outline: 0; selection-background-color: {ACCENT_SOFT};
                               selection-color: {TEXT}; }}
QComboBox QAbstractItemView::item {{ padding: 5px 8px; border-radius: 5px; border: none; }}
QComboBox QAbstractItemView::item:hover, QComboBox QAbstractItemView::item:selected {{
    background: {ACCENT_SOFT}; color: {TEXT}; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}
QLineEdit#ask {{ border-radius: 10px; padding: 8px 10px; }}

QTextBrowser {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; padding: 8px 6px; }}
QTreeWidget {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 4px; }}
QTreeWidget::item {{ padding: 3px 2px; border-radius: 4px; }}
QTreeWidget::item:hover {{ background: {SURFACE_3}; }}
QTreeWidget::item:selected {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
QHeaderView::section {{ background: transparent; color: {MUTED}; border: none; padding: 2px 4px; }}
QCheckBox::indicator, QTreeWidget::indicator {{ width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid {BORDER_STRONG}; background: {SURFACE}; }}
QCheckBox::indicator:checked, QTreeWidget::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QTreeWidget::indicator:indeterminate {{ background: #3b4580; border-color: {ACCENT}; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 3px 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER_STRONG}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QScrollBar:horizontal {{ height: 0; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:vertical {{ height: 8px; }}
QProgressBar {{ background: transparent; border: none; max-height: 2px; }}
QProgressBar::chunk {{ background: {ACCENT}; }}
QMenu {{ background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; border-radius: 8px; padding: 5px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QMenu::icon {{ padding-left: 8px; }}
"""
