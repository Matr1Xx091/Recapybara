"""Rounded popups without square corners.

Qt popups (menus, combo box lists) are rectangular native windows: a rounded stylesheet border leaves dark square
corners and Windows adds a rectangular shadow. The filter makes their windows transparent and frameless before they
are first shown, and gives combo boxes a delegate that honours the ::item styles (rounded soft highlight).
"""
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QMenu,
                               QScrollBar, QStyledItemDelegate, QWidget)


def _make_translucent(w: QWidget) -> None:
    if w.property("_rounded_popup"):
        return
    w.setProperty("_rounded_popup", True)
    w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    w.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
    w.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)


def _scroll_parent(w: QWidget) -> QAbstractScrollArea | None:
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, QAbstractScrollArea):
            return p
        p = p.parentWidget()
    return None


class PopupStyler(QObject):
    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QWidget):
            # the mouse wheel must never change a setting by accident: it scrolls the page instead
            target = obj
            while target is not None and not isinstance(target, (QComboBox, QAbstractSlider, QAbstractSpinBox)):
                target = target.parentWidget() if not target.isWindow() else None
            if target is not None and not isinstance(target, QScrollBar):
                area = _scroll_parent(target)
                if area is not None:
                    QApplication.sendEvent(area.verticalScrollBar(), event)
                return True
        if event.type() == QEvent.Type.Polish and isinstance(obj, QWidget):
            if isinstance(obj, QMenu):
                _make_translucent(obj)
            elif isinstance(obj, QComboBox) and not obj.property("_styled_delegate"):
                obj.setProperty("_styled_delegate", True)
                obj.setItemDelegate(QStyledItemDelegate(obj))
            elif obj.metaObject().className() == "QComboBoxPrivateContainer":
                _make_translucent(obj)
                obj.setStyleSheet("QComboBoxPrivateContainer { background: transparent; border: none; }")
        return False


def install(app) -> PopupStyler:
    f = PopupStyler(app)
    app.installEventFilter(f)
    return f
