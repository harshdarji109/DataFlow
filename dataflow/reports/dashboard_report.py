"""Shared report HTML and dashboard chart/table exports."""

import base64
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from dataflow.reports.chart_render import paint_chart
from dataflow.reports.exporters import atomic_output, protect_destination
from dataflow.shared import write_csv_rows
from dataflow.storage.dashboards import calculate, target
from dataflow.storage.metadata import ProjectError

STYLE = """<style>body{font-family:Arial,sans-serif;font-size:11pt;color:#17394a}
h1,h2{color:#006e65}table{border-collapse:collapse;width:100%;margin-bottom:14px}
td,th{text-align:left;padding:5px;border:1px solid #dce5eb}th{background:#e6f3ef}
p{margin:8px 0}img{max-width:100%}</style>"""

CHART_PLACEHOLDER = "<!--DATAFLOW_CHART_PLACEHOLDER-->"


@dataclass(frozen=True)
class PreparedDashboardSection:
    html: str
    config: Any
    result: Any


@dataclass(frozen=True)
class PreparedDashboardExport:
    project: Any
    config: Any
    destination: Path
    suffix: str
    overwrite: bool
    result: Any
    meta_rows: list[tuple[str, Any]]
    section: PreparedDashboardSection | None = None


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
    """Render the displayed chart data into a standalone printable image on the GUI thread."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    from dataflow.reports.pdf_report import report_font, require_gui_thread

    require_gui_thread("Chart export requires the DataFlow application or headless worker.")
    image = QImage(700, 320, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setFont(QFont(report_font(), 9))
    try:
        paint_chart(
            painter,
            image.rect(),
            config.chart,
            result.groups,
            empty_text="No numeric data",
            show_vertical_values=True,
        )
    finally:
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


def prepare_dashboard_section(project, config):
    """Worker-safe preparation of dashboard HTML section with a chart placeholder."""
    result = calculate(project, config)
    html = (
        "<h2>Dashboard results</h2>"
        + table(("Setting", "Value"), metadata(project, config, result))
        + CHART_PLACEHOLDER
        + table(("Group", "Value"), result.groups)
    )
    return PreparedDashboardSection(html=html, config=config, result=result)


def render_dashboard_section(prepared):
    """GUI-thread rendering of the chart image into a prepared dashboard section."""
    encoded = chart_png(prepared.config, prepared.result)
    chart_tag = f'<p><img width="620" src="data:image/png;base64,{encoded}"></p>'
    return prepared.html.replace(CHART_PLACEHOLDER, chart_tag, 1)


def dashboard_section(project, config):
    return render_dashboard_section(prepare_dashboard_section(project, config))


def prepare_dashboard_export(project, config, destination, *, overwrite=False):
    """Worker-safe preparation of dashboard exports (never touches Qt font/painter/PDF APIs)."""
    protect_destination(project, destination)
    dest_path = Path(destination)
    suffix = dest_path.suffix.lower()
    if suffix not in (".csv", ".html", ".pdf"):
        raise ProjectError("Choose CSV, HTML or PDF for the dashboard.")
    if suffix == ".csv":
        result = calculate(project, config)
        return PreparedDashboardExport(
            project=project,
            config=config,
            destination=dest_path,
            suffix=suffix,
            overwrite=overwrite,
            result=result,
            meta_rows=metadata(project, config, result),
            section=None,
        )
    section = prepare_dashboard_section(project, config)
    return PreparedDashboardExport(
        project=project,
        config=config,
        destination=dest_path,
        suffix=suffix,
        overwrite=overwrite,
        result=section.result,
        meta_rows=[],
        section=section,
    )


def finalize_dashboard_export(prepared):
    """Finalize dashboard export (renders chart/PDF on GUI thread when needed) and record export."""
    if prepared.suffix == ".csv":

        def write(path):
            def _rows():
                yield ("Setting", "Value")
                yield from prepared.meta_rows
                yield ()
                yield ("Group", "Value")
                yield from prepared.result.groups

            write_csv_rows(path, None, _rows())

    else:
        document = (
            "<!doctype html><html><meta charset='utf-8'>"
            + STYLE
            + "<h1>DataFlow analytics report</h1>"
            + render_dashboard_section(prepared.section)
            + "</html>"
        )

        def write(path):
            if prepared.suffix == ".html":
                path.write_text(document, encoding="utf-8")
            else:
                from dataflow.reports.pdf_report import write_pdf

                write_pdf(path, document)

    output = atomic_output(prepared.destination, write, overwrite=prepared.overwrite)
    if prepared.config.target_type == "run":
        from dataflow.storage.analytics import AnalyticsStore
        from dataflow.storage.lineage import record_export

        record_export(
            AnalyticsStore(prepared.project),
            prepared.config.target_id,
            "dashboard",
            output,
        )
    return output


def export_dashboard(project, config, destination, *, overwrite=False):
    prepared = prepare_dashboard_export(project, config, destination, overwrite=overwrite)
    return finalize_dashboard_export(prepared)
