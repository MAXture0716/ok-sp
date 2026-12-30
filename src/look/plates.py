"""框架自带的框直接放在底上时，画成和日常页一样的玻璃卡片；滚动区贴着上下两边淡出。

整个窗口只留一层玻璃：框里再套的框是平底，弹窗和小窗里的照原样。
"""
from math import ceil

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QScrollArea, QWidget
from shiboken6 import isValid

from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.theme import set_style_property
from src.look import glass
from src.look.controls import ramp, solid, tone
from src.look.motion import cut
from src.look.patching import restore

PLATE = 'plate'


def canvas(box):
    """这个框的玻璃画在谁身上：它所在滚动区的整块内容，没有滚动区就是那一页。套在别的框里、不在主窗口的页里就没有。"""
    win, spot, w = box.window(), None, box.parentWidget()
    stack = getattr(win, 'stack', None)
    if stack is None or not hasattr(win, 'look_paint'):
        return None
    while w is not None and w is not stack:
        if isinstance(w, Card):
            return None
        up = w.parentWidget()
        if spot is None and (up is stack or up is not None and isinstance(up.parentWidget(), QScrollArea)
                             and up.parentWidget().widget() is w):
            spot = w
        w = up
    return spot if w is stack else None


class Canvas(QObject):
    """自己画之前，先把上面每个框的玻璃和影子画好。框动了、藏了，影子跟着重画。"""

    def __init__(self, widget):
        super().__init__(widget)
        self.widget, self.boxes, self.edges = widget, [], []
        widget.look_canvas = self
        widget.installEventFilter(self)
        area = widget.parentWidget() and widget.parentWidget().parentWidget()
        rolls = isinstance(area, QScrollArea) and area.widget() is widget
        self.edges = [Edge(area if rolls else widget, side) for side in ('top', 'bottom', 'right')]
        restore(widget, self.leave)

    def add(self, box):
        if box not in self.boxes:
            self.boxes = [b for b in self.boxes if isValid(b)] + [box]
            box.installEventFilter(self)
            self.widget.update()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.widget:
            if kind == QEvent.Paint:
                self.paint(event.region())
        elif kind in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide):
            self.widget.update()
        return False

    def paint(self, region):
        d, far = self.widget.devicePixelRatioF(), glass.MARGIN
        with QPainter(self.widget) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            for box in self.boxes:
                if isValid(box) and box.property(PLATE) and box.isVisibleTo(self.widget):
                    rect = QRectF(box.mapTo(self.widget, QPoint()), box.size())
                    if region.intersects(rect.adjusted(-far, -far, far, far).toAlignedRect()):
                        glass.plate(p, rect, 'card', d)

    def leave(self):
        self.widget.removeEventFilter(self)
        del self.widget.look_canvas
        for edge in self.edges:
            edge.hide()
            edge.deleteLater()
        self.deleteLater()


class Edge(QWidget):
    """贴着一边的一条，用窗口的底淡出。影子到右边、下边时收住，不会被齐齐切断；上下还有东西没滚出来时多淡一截。"""
    THIN, DEEP = 14, 34

    def __init__(self, host, side):
        super().__init__(host)
        self.host, self.side, self.kept = host, side, {}
        self.area = host if isinstance(host, QScrollArea) else None
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        if self.area:
            self.area.verticalScrollBar().valueChanged.connect(self.lay)
            self.area.verticalScrollBar().rangeChanged.connect(self.lay)
            self.area.viewport().installEventFilter(self)       # 滚动区自己先收到消息，那时里面这一块还是旧的大小
        host.installEventFilter(self)
        self.lay()
        self.show()

    def lay(self, *_):
        view = self.area.viewport().geometry() if self.area else self.host.rect()
        if self.side == 'right':
            view.setLeft(view.right() + 1 - self.THIN)
        elif self.side == 'bottom':
            view.setTop(view.bottom() + 1 - self.DEEP)
        else:
            view.setHeight(self.DEEP)
        self.setGeometry(view)
        self.raise_()
        self.update()

    def eventFilter(self, _, event):
        if event.type() in (QEvent.Resize, QEvent.Show):
            self.lay()
        return False

    def left(self):
        """这一边还有多少没滚出来。"""
        bar = self.area and self.area.verticalScrollBar()
        return 0 if not bar or self.side == 'right' else bar.value() if self.side == 'top' else bar.maximum() - bar.value()

    def paintEvent(self, _):
        if not hasattr(self.window(), 'look_paint'):
            return
        with QPainter(self) as p:
            if self.side != 'top':
                self.draw(p, self.THIN, 1)
            if self.left() >= 1:
                self.draw(p, self.DEEP, cut(self.left() / self.THIN))

    def draw(self, p, deep, strength):
        win, d = self.window(), self.devicePixelRatioF()
        at = self.mapTo(win, QPoint())
        key = self.size(), at, win.size(), d, glass.look(), glass.dark()
        if self.kept.get(deep, (None,))[0] != key:
            image = QPixmap(ceil(self.width() * d), ceil(self.height() * d))
            image.setDevicePixelRatio(d)
            image.fill(Qt.transparent)
            start, end = {'right': (QPointF(self.width() - deep, 0), QPointF(self.width(), 0)), 'top': (QPointF(0, deep), QPointF()),
                          'bottom': (QPointF(0, self.height() - deep), QPointF(0, self.height()))}[self.side]
            with QPainter(image) as q:
                q.save()
                q.translate(-QPointF(at))
                win.look_paint(q)
                q.restore()
                q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                q.fillRect(self.rect(), ramp(QLinearGradient(start, end)))
            self.kept[deep] = key, image
        p.setOpacity(strength)
        p.drawPixmap(0, 0, self.kept[deep][1])


class Settle(QObject):
    """框露面、换了地方时，看它该不该是玻璃。"""

    def eventFilter(self, box, event):
        if event.type() in (QEvent.Show, QEvent.ParentChange) and box.isVisible():
            where = canvas(box)
            if bool(box.property(PLATE)) != (where is not None):
                set_style_property(box, PLATE, where is not None)
            if where is not None:
                (getattr(where, 'look_canvas', None) or Canvas(where)).add(box)
        return False


def box(widget):
    """记住这个框，露面时再决定。"""
    if Settle.one is None:
        Settle.one = Settle()
    widget.installEventFilter(Settle.one)

    def undo():
        widget.removeEventFilter(Settle.one)
        if widget.property(PLATE):
            set_style_property(widget, PLATE, False)

    restore(widget, undo)


Settle.one = None


def row_paint(original):
    """两行之间的细线，两头各让开一点，不顶到卡片的边。"""
    def paint(row, event):
        original(row, event)
        if not row.property('first'):
            with QPainter(row) as p:
                solid(p, QRectF(20, 0, row.width() - 40, 1), 0, tone('border'))
    return paint


def patches():
    from ok.ui.qt.kit.cards import SettingRow
    return [(SettingRow, 'paintEvent', row_paint)], [(Card, '__init__', box)]
