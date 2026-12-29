"""Shared QPainter chart renderer used by the interactive UI and printable reports."""

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen

DEFAULT_PALETTE = {
    "empty": "#52637a",
    "bar_axis": "#cbd5dd",
    "vertical_axis": "#a7bac4",
    "label": "#17394a",
    "value": "#52637a",
    "positive": "#007867",
    "negative": "#8194a9",
}


def paint_chart(
    painter,
    rect,
    kind,
    values,
    *,
    palette=None,
    return_regions=False,
    empty_text="No numeric data",
    show_vertical_values=False,
):
    """Paint a bar, column, line, or distribution chart into ``rect`` via ``painter``."""
    colors = {**DEFAULT_PALETTE, **(palette or {})}
    rect_f = QRectF(rect)
    data = [
        (str(k) if k is not None else "(null)", v)
        for k, v in list(values)[:10]
        if v is not None
    ]
    regions = []
    if not data:
        painter.setPen(QColor(colors["empty"]))
        painter.drawText(rect_f, Qt.AlignmentFlag.AlignCenter, empty_text)
        return regions if return_regions else None

    if kind == "bar":
        max_abs = max(abs(v) for _, v in data) or 1
        top = rect_f.top() + 8.0
        height = min(36.0, max(12.0, (rect_f.height() - 16.0) / len(data)))
        left = rect_f.left() + min(180.0, rect_f.width() * 0.30)
        right = max(left + 20.0, rect_f.right() - 96.0)
        zero = left + (right - left) / 2.0 if any(v < 0 for _, v in data) else left
        extent = min(zero - left, right - zero) if zero > left else right - left
        painter.setPen(QColor(colors["bar_axis"]))
        painter.drawLine(QLineF(zero, top, zero, top + height * len(data)))
        bar_height = max(4.0, min(14.0, height * 0.5))
        label_width = max(10.0, left - rect_f.left() - 8.0)
        val_width = max(16.0, rect_f.right() - (right + 8.0))
        for i, (name, value) in enumerate(data):
            y = top + i * height
            painter.setPen(QColor(colors["label"]))
            painter.drawText(
                QRectF(rect_f.left() + 4.0, y, label_width - 4.0, height),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, max(8, int(label_width - 8))
                ),
            )
            bar_width = float(value / max_abs) * extent
            if value:
                bar_rect = QRectF(
                    min(zero, zero + bar_width),
                    y + (height - bar_height) / 2.0,
                    abs(bar_width),
                    bar_height,
                )
                painter.fillRect(
                    bar_rect,
                    QColor(colors["positive"]) if value > 0 else QColor(colors["negative"]),
                )
                regions.append((bar_rect, name, value))
            painter.setPen(QColor(colors["value"]))
            painter.drawText(
                QRectF(right + 8.0, y, val_width, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(
                    str(value), Qt.TextElideMode.ElideRight, max(8, int(val_width - 4))
                ),
            )
        return regions if return_regions else None

    left = rect_f.left() + 20.0
    right = max(left + 20.0, rect_f.right() - 20.0)
    top = rect_f.top() + 20.0
    bottom = max(top + 20.0, rect_f.bottom() - 55.0)
    low = min(0, min(v for _, v in data))
    high = max(0, max(v for _, v in data))
    span = high - low or 1
    zero = bottom - float((0 - low) / span) * (bottom - top)
    width = (right - left) / len(data)
    painter.setPen(QColor(colors["vertical_axis"]))
    painter.drawLine(QLineF(left, zero, right, zero))
    previous = None
    for i, (name, value) in enumerate(data):
        x = left + (i + 0.5) * width
        y = bottom - float((value - low) / span) * (bottom - top)
        color = QColor(colors["positive"]) if value >= 0 else QColor(colors["negative"])
        if kind == "line":
            point = QPointF(x, y)
            painter.setPen(QPen(color, 2))
            if previous is not None:
                painter.drawLine(QLineF(previous, point))
            painter.setBrush(color)
            painter.drawEllipse(point, 4, 4)
            previous = point
            region = QRectF(x - 8.0, y - 8.0, 16.0, 16.0)
        else:
            region = QRectF(
                x - width * 0.32, min(y, zero), width * 0.64, max(2.0, abs(y - zero))
            )
            painter.fillRect(region, color)
        regions.append((region, name, value))
        if show_vertical_values:
            painter.setPen(QColor(colors["label"]))
            painter.drawText(
                QRectF(x - width / 2.0, max(rect_f.top(), y - 20.0), width, 18.0),
                Qt.AlignmentFlag.AlignHCenter,
                painter.fontMetrics().elidedText(
                    str(value), Qt.TextElideMode.ElideRight, max(8, int(width))
                ),
            )
        painter.setPen(QColor(colors["value"]))
        painter.drawText(
            QRectF(x - width / 2.0, bottom + 8.0, width, 38.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            painter.fontMetrics().elidedText(
                name, Qt.TextElideMode.ElideRight, max(12, int(width - 5))
            ),
        )
    return regions if return_regions else None
