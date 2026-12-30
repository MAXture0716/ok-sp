"""根据社区路线的局部坐标画示意图。无需地图图片或网络。"""
from math import isfinite


def chart(parent):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QWidget

    class RouteChart(QWidget):
        points = ()

        def __init__(self):
            super().__init__(parent)
            self.setAccessibleName('路线示意图，绿色为起点，橙色为终点')
            self.setMinimumSize(148, 100)
            self.hide()

        def display(self, route):
            points = (route or {}).get('points', ())
            self.points = points if len(points) >= 2 else ()
            self.setVisible(bool(self.points))
            self.update()

        def paintEvent(self, event):
            if not self.points:
                return
            x, y = zip(*self.points)
            left, right, bottom, top = min(x), max(x), min(y), max(y)
            if not all(map(isfinite, (left, right, bottom, top))):
                return
            w, h = self.width(), self.height()
            scale = min((w-32)/max(.01, right-left), (h-52)/max(.01, top-bottom))

            def pos(pair):
                return QPointF(w/2 + (pair[0]-(left+right)/2)*scale,
                               (h-20)/2 - (pair[1]-(bottom+top)/2)*scale)

            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#182635'))
            painter.drawRoundedRect(QRectF(self.rect()), 9, 9)
            start, end = pos(self.points[0]), pos(self.points[-1])
            line = QPainterPath(start)
            for point in self.points[1:]:
                line.lineTo(pos(point))
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor('#a7d6f9'), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(line)
            painter.setPen(Qt.NoPen)
            for center, color, name, radius, x0 in (
                    (start, '#60dfbd', '起点', 6, 0), (end, '#ffbd70', '终点', 4.5, w//2)):
                painter.setBrush(QColor(color))
                painter.drawEllipse(center, radius, radius)
                painter.setPen(QColor(color))
                painter.drawText(QRectF(x0, h-26, w//2, 22), Qt.AlignCenter, name)
                painter.setPen(Qt.NoPen)
            painter.end()

    return RouteChart()
