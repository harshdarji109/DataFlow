"""Small, consistent line icons drawn with Qt."""

from itertools import pairwise

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


def icon(name, color, size=20):
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    def line(*points):
        for start, end in pairwise(points):
            painter.drawLine(QPointF(*start), QPointF(*end))

    def rect(x, y, w, h, radius=1.5):
        painter.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    def circle(x, y, radius):
        painter.drawEllipse(QPointF(x, y), radius, radius)

    if name == "logo":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        rect(1, 1, 22, 22, 5)
        painter.setBrush(QColor("#ffffff"))
        rect(6, 13, 3, 6, 1)
        rect(10.5, 9, 3, 10, 1)
        rect(15, 5, 3, 14, 1)
    elif name == "overview":
        line((3, 10), (12, 3), (21, 10))
        line((5, 9), (5, 21), (19, 21), (19, 9))
        rect(10, 14, 4, 7, 0.5)
    elif name == "projects":
        line((3, 7), (3, 4.5), (10, 4.5), (12, 7), (20, 7), (21, 9), (21, 20))
        line((21, 20), (3, 20), (3, 7), (21, 7))
    elif name == "import":
        line((12, 3), (12, 15))
        line((7.5, 10.5), (12, 15), (16.5, 10.5))
        line((4, 15), (4, 21), (20, 21), (20, 15))
    elif name == "profile":
        rect(3, 4, 13, 16)
        line((6, 8), (13, 8))
        line((6, 12), (10, 12))
        circle(16, 15, 4)
        line((19, 18), (22, 21))
    elif name in ("pipelines", "joins"):
        rect(3, 3, 6, 6)
        rect(15, 3, 6, 6)
        rect(9, 15, 6, 6)
        line((9, 6), (15, 6))
        line((18, 9), (18, 12), (12, 12), (12, 15))
    elif name in ("history", "schedules"):
        circle(12, 12, 9)
        line((12, 7), (12, 12), (16, 14.5))
    elif name == "dashboard":
        line((3, 3), (3, 21), (21, 21))
        rect(6, 12, 3, 6, 0.7)
        rect(11, 8, 3, 10, 0.7)
        rect(16, 4, 3, 14, 0.7)
    elif name == "reports":
        line((16, 3), (5, 3), (5, 21), (19, 21), (19, 6), (16, 3), (16, 7), (19, 7))
        line((8, 11), (16, 11))
        line((8, 15), (16, 15))
    painter.end()
    return QIcon(pixmap)

