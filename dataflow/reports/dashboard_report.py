"""Shared report HTML and dashboard chart/table exports."""

import base64
import csv
from html import escape
from pathlib import Path

from dataflow.reports.exporters import atomic_output, protect_destination
from dataflow.storage.dashboards import calculate, target
from dataflow.storage.metadata import ProjectError

STYLE = """<style>body{font-family:Arial,sans-serif;font-size:11pt;color:#17394a}
h1,h2{color:#006e65}table{border-collapse:collapse;width:100%;margin-bottom:14px}
td,th{text-align:left;padding:5px;border:1px solid #dce5eb}th{background:#e6f3ef}
p{margin:8px 0}img{max-width:100%}</style>"""


def table(headers, rows):
    rows = list(rows) or [("No records", *("" for _ in headers[1:]))]
    return (
        "<table cellspacing='0' cellpadding='5'><thead><tr>"
        + "".join(f"<th>{escape(str(h))}</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in rows
        )
        + "</tbody></table>"
    )


def chart_png(config, result):
    """Render the displayed chart data into a standalone printable image."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QLineF, QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen

    if QGuiApplication.instance() is None:
        raise ProjectError("Chart export requires the DataFlow application or headless worker.")
    image = QImage(700, 320, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    from dataflow.reports.pdf_report import report_font
    painter.setFont(QFont(report_font(), 9))
    values = [
        (str(k) if k is not None else "(null)", v) for k, v in result.groups[:10] if v is not None
    ]
    if not values:
        painter.setPen(QColor("#52637a"))
        painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter, "No numeric data")
    elif config.chart == "bar":
        limit = max(abs(v) for _, v in values) or 1
        zero = 360 if any(v < 0 for _, v in values) else 180
        extent = min(zero - 180, 590 - zero) if zero > 180 else 410
        height = 300 / len(values)
        painter.setPen(QColor("#cbd5dd"))
        painter.drawLine(QLineF(zero, 5, zero, 310))
        for i, (name, value) in enumerate(values):
            y = i * height + 5
            painter.setPen(QColor("#17394a"))
            painter.drawText(
                QRectF(5, y, 165, height),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 155),
            )
            width = float(value / limit) * extent
            painter.fillRect(
                QRectF(min(zero, zero + width), y + height * 0.25, abs(width), height * 0.5),
                QColor("#007867") if value >= 0 else QColor("#8194a9"),
            )
            painter.drawText(
                QRectF(595, y, 100, height), Qt.AlignmentFlag.AlignVCenter, str(value)[:15]
            )
    else:
        low, high = min(0, min(v for _, v in values)), max(0, max(v for _, v in values))
        span = high - low or 1
        zero = 250 - float((0 - low) / span) * 220
        width = 660 / len(values)
        painter.setPen(QColor("#a7bac4"))
        painter.drawLine(QLineF(20, zero, 680, zero))
        last = None
        for i, (name, value) in enumerate(values):
            x, y = 20 + (i + 0.5) * width, 250 - float((value - low) / span) * 220
            point = QPointF(x, y)
            color = QColor("#007867") if value >= 0 else QColor("#8194a9")
            if config.chart == "line":
                painter.setPen(QPen(color, 2))
                if last is not None:
                    painter.drawLine(QLineF(last, point))
                painter.setBrush(color)
                painter.drawEllipse(point, 4, 4)
                last = point
            else:
                painter.fillRect(
                    QRectF(x - width * 0.3, min(y, zero), width * 0.6, max(2, abs(y - zero))), color
                )
            painter.setPen(QColor("#17394a"))
            painter.drawText(
                QRectF(x - width / 2, max(0, y - 20), width, 18),
                Qt.AlignmentFlag.AlignHCenter,
                painter.fontMetrics().elidedText(
                    str(value), Qt.TextElideMode.ElideRight, int(width)
                ),
            )
            painter.drawText(
                QRectF(x - width / 2, 260, width, 40),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                painter.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, max(8, int(width - 4))
                ),
            )
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return base64.b64encode(bytes(data)).decode("ascii")


def metadata(project, config, result):
    return [
        ("Dashboard", config.name or "Untitled"),
        ("Dataset", target(project, config)[2]),
        ("Dataset ID", config.target_id),
        ("Chart", config.chart),
        ("Group", config.group or "All rows"),
        ("Measure", config.measure or "Rows"),
        ("Aggregation", "numeric count" if config.chart == "distribution" else config.operation),
        (
            "Filters",
            " AND ".join(f"{c} = {v if v is not None else '(null)'}" for c, v in config.filters)
            or "All rows",
        ),
        (
            "Date range",
            f"{config.date_column or '-'}: {config.date_from or 'Any'} to {config.date_to or 'Any'}",
        ),
        ("Matching rows", result.matched),
        ("Aggregate", result.aggregate),
        ("Skipped nonnumeric", result.skipped),
    ]


def dashboard_section(project, config):
    result = calculate(project, config)
    return (
        "<h2>Dashboard results</h2>"
        + table(("Setting", "Value"), metadata(project, config, result))
        + f'<p><img width="620" src="data:image/png;base64,{chart_png(config, result)}"></p>'
        + table(("Group", "Value"), result.groups)
    )


def export_dashboard(project, config, destination, *, overwrite=False):
    protect_destination(project, destination)
    suffix = Path(destination).suffix.lower()
    if suffix not in (".csv", ".html", ".pdf"):
        raise ProjectError("Choose CSV, HTML or PDF for the dashboard.")
    if suffix == ".csv":
        result = calculate(project, config)

        def write(path):
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("Setting", "Value"))
                writer.writerows(metadata(project, config, result))
                writer.writerow(())
                writer.writerow(("Group", "Value"))
                writer.writerows(result.groups)
    else:
        document = (
            "<!doctype html><html><meta charset='utf-8'>"
            + STYLE
            + "<h1>DataFlow analytics report</h1>"
            + dashboard_section(project, config)
            + "</html>"
        )

        def write(path):
            if suffix == ".html":
                path.write_text(document, encoding="utf-8")
            else:
                from dataflow.reports.pdf_report import write_pdf

                write_pdf(path, document)

    return atomic_output(destination, write, overwrite=overwrite)
