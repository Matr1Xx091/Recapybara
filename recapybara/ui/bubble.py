"""Small round button that stays on screen while the docked window is hidden; a click brings the window back."""
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QMenu, QWidget, QWidgetAction

from recapybara.ui import icons, theme

SIZE = 52
# the circle shows the middle of the app icon: its blue background fills the whole circle, the capybara is large
ICON_ZOOM = 1.22


class ReturnBubble(QWidget):
    clicked = Signal()
    moved = Signal(int, int)
    hide_forever = Signal()
    hide_once = Signal()
    quit_app = Signal()

    def __init__(self, icon_path: str):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(SIZE, SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Recapybara 2.2: открыть окно\nМожно перетащить, правый клик — меню")
        self._img = QImage(icon_path)
        self._hover = False
        self._press: QPoint | None = None
        self._origin = QPoint()
        self._dragging = False

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(3, 3, SIZE - 6, SIZE - 6)
        # soft shadow under the circle
        p.setPen(Qt.PenStyle.NoPen)
        for i, a in ((3, 30), (2, 45), (1, 60)):
            p.setBrush(QColor(0, 0, 0, a))
            p.drawEllipse(r.adjusted(-i, -i + 1.5, i, i + 1.5))
        # solid round background in the icon's own blue, then the icon itself, clipped to the circle
        grad = QLinearGradient(QPointF(0, r.top()), QPointF(0, r.bottom()))
        grad.setColorAt(0, QColor("#7a86ff"))
        grad.setColorAt(1, QColor("#4a48c9"))
        p.setBrush(grad)
        p.drawEllipse(r)
        clip = QPainterPath()
        clip.addEllipse(r)
        p.save()
        p.setClipPath(clip)
        side = r.width() * ICON_ZOOM
        p.drawImage(QRectF(r.center().x() - side / 2, r.center().y() - side / 2, side, side), self._img)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#ffffff") if self._hover else QColor(255, 255, 255, 70), 2 if self._hover else 1.2))
        p.drawEllipse(r.adjusted(0.6, 0.6, -0.6, -0.6))

    def enterEvent(self, _e) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = False
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._origin = self.pos()
            self._dragging = False

    def mouseMoveEvent(self, e) -> None:
        if self._press is None:
            return
        delta = e.globalPosition().toPoint() - self._press
        if self._dragging or delta.manhattanLength() > 5:
            self._dragging = True
            self.move(self._origin + delta)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        self._press = None
        if self._dragging:
            self._keep_on_screen()
            self.moved.emit(self.x(), self.y())
        else:
            self.clicked.emit()

    def contextMenuEvent(self, e) -> None:
        menu = QMenu(self)
        show = QAction(icons.icon("monitor"), "Открыть окно", menu)
        show.triggered.connect(self.clicked)
        once = QAction(icons.icon("eye_off"), "Убрать значок", menu)
        once.setToolTip("До следующего сворачивания окна")
        once.triggered.connect(self.hide_once)
        off = QAction(icons.icon("x"), "Убрать значок навсегда", menu)
        off.setToolTip("Вернуть можно в настройках")
        off.triggered.connect(self.hide_forever)
        menu.setToolTipsVisible(True)
        menu.addAction(show)
        menu.addAction(once)
        menu.addAction(off)
        menu.addSeparator()
        # QMenu cannot colour a single item: a small red row as a widget action
        quit_row = QLabel()
        quit_row.setText("Закрыть программу")
        quit_row.setObjectName("quitRow")
        quit_row.setStyleSheet(
            f"QLabel#quitRow {{ color: {theme.ERROR}; font-weight: 600; padding: 6px 22px 6px 12px;"
            f" border-radius: 5px; background: transparent; }}"
            f"QLabel#quitRow:hover {{ background: #3a1e22; color: #ff9a9a; }}")
        quit_row.setCursor(Qt.CursorShape.PointingHandCursor)
        quit_act = QWidgetAction(menu)
        quit_act.setDefaultWidget(quit_row)
        quit_act.triggered.connect(self.quit_app)
        quit_row.mousePressEvent = lambda _ev: (menu.close(), self.quit_app.emit())
        menu.addAction(quit_act)
        menu.exec(e.globalPos())

    def place(self, pos: list, screen) -> None:
        """pos = [x, y] saved earlier, or empty for the middle of the right edge of the screen."""
        avail = screen.availableGeometry()
        if len(pos) == 2:
            self.move(int(pos[0]), int(pos[1]))
        else:
            self.move(avail.right() - SIZE - 8, avail.center().y() - SIZE // 2)
        self._keep_on_screen()

    def _keep_on_screen(self) -> None:
        screen = self.screen()
        if not screen:
            return
        a = screen.availableGeometry()
        self.move(max(a.left(), min(self.x(), a.right() - SIZE)), max(a.top(), min(self.y(), a.bottom() - SIZE)))
