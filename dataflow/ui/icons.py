"""Small, consistent line icons drawn with Qt."""

from itertools import pairwise

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def icon(name, color, size=20):
    key = (str(name), str(color), int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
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
    elif name == "pipelines":
        rect(3, 3, 6, 6)
        rect(15, 3, 6, 6)
        rect(9, 15, 6, 6)
        line((9, 6), (15, 6))
        line((18, 9), (18, 12), (12, 12), (12, 15))
    elif name == "joins":
        circle(5, 6, 2)
        circle(5, 18, 2)
        circle(19, 12, 2)
        line((7, 6), (10, 6), (14, 12), (17, 12))
        line((7, 18), (10, 18), (14, 12))
    elif name == "history":
        circle(12, 12, 9)
        line((12, 7), (12, 12), (16, 14.5))
    elif name == "schedules":
        rect(3, 5, 18, 16, 2)
        line((3, 10), (21, 10))
        line((8, 3), (8, 7))
        line((16, 3), (16, 7))
        line((8, 15), (12, 15))
    elif name == "dashboard":
        line((3, 3), (3, 21), (21, 21))
        rect(6, 12, 3, 6, 0.7)
        rect(11, 8, 3, 10, 0.7)
        rect(16, 4, 3, 14, 0.7)
    elif name == "sql":
        rect(3, 4, 18, 16, 2)
        line((10, 8), (6, 12), (10, 16))
        line((13, 16), (18, 16))
    elif name == "connections":
        rect(3, 3, 18, 18, 3)
        line((3, 9), (21, 9))
        line((3, 15), (21, 15))
    elif name == "workflow":
        rect(2, 3, 7, 6)
        rect(2, 15, 7, 6)
        rect(15, 9, 7, 6)
        line((9, 6), (12, 6), (12, 12), (15, 12))
        line((9, 18), (12, 18), (12, 12))
    elif name == "schema_guard":
        line((12, 3), (20, 6), (19, 15), (12, 21), (5, 15), (4, 6), (12, 3))
        line((8, 12), (11, 15), (16, 9))
    elif name == "datatime":
        circle(12, 12, 9)
        line((12, 6), (12, 12), (16, 15))
        line((4, 3), (4, 8), (9, 8))
    elif name == "lineage":
        circle(5, 5, 2)
        circle(19, 5, 2)
        rect(9, 10, 6, 5)
        circle(12, 21, 2)
        line((5,7),(5,12),(9,12))
        line((19,7),(19,12),(15,12))
        line((12,15),(12,19))
    elif name == "reports":
        line((16, 3), (5, 3), (5, 21), (19, 21), (19, 6), (16, 3), (16, 7), (19, 7))
        line((8, 11), (16, 11))
        line((8, 15), (16, 15))
    painter.end()
    result = QIcon(pixmap)
    _ICON_CACHE[key] = result
    return result

