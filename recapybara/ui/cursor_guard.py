"""«Обычный указатель мыши»: every widget keeps the plain arrow (no hand over buttons, no I-beam over text).

Done per widget instead of QApplication.setOverrideCursor: the override cursor disturbs Qt's hover tracking on
Windows (a button could stay highlighted after the switch). The guard watches cursor changes, so widgets that set
their cursor later (popups, web views showing an I-beam, labels with selectable text) stay arrows too, and the
original cursors come back when the option is switched off."""
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QWidget

_SAVED = "_rcp_saved_cursor"
ARROW = Qt.CursorShape.ArrowCursor


class CursorGuard(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.active = False
        self._busy = False

    def set_active(self, on: bool) -> None:
        app = QApplication.instance()
        if on == self.active or app is None:
            return
        self.active = on
        if on:
            app.installEventFilter(self)
            for w in app.allWidgets():
                self._flatten(w)
        else:
            app.removeEventFilter(self)
            for w in app.allWidgets():
                self._restore(w)

    def _flatten(self, w: QWidget) -> None:
        if not w.testAttribute(Qt.WidgetAttribute.WA_SetCursor) or w.cursor().shape() == ARROW:
            return
        if w.property(_SAVED) is None:
            w.setProperty(_SAVED, int(w.cursor().shape().value))
        self._busy = True
        try:
            w.setCursor(ARROW)
        finally:
            self._busy = False

    def _restore(self, w: QWidget) -> None:
        saved = w.property(_SAVED)
        if saved is None:
            return
        w.setProperty(_SAVED, None)
        self._busy = True
        try:
            w.setCursor(Qt.CursorShape(int(saved)))
        finally:
            self._busy = False

    def eventFilter(self, obj, event) -> bool:
        if self.active and not self._busy and isinstance(obj, QWidget) and \
                event.type() in (QEvent.Type.CursorChange, QEvent.Type.Polish, QEvent.Type.Show):
            if event.type() == QEvent.Type.CursorChange and obj.testAttribute(Qt.WidgetAttribute.WA_SetCursor) \
                    and obj.cursor().shape() != ARROW:
                obj.setProperty(_SAVED, int(obj.cursor().shape().value))  # remember the newest wish
            self._flatten(obj)
        return False
