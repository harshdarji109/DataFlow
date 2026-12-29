"""Print the same escaped report document to a paginated A4 PDF."""

import os
import re
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF, QThread
from PySide6.QtGui import (
    QFont,
    QFontDatabase,
    QGuiApplication,
    QPageLayout,
    QPageSize,
    QPdfWriter,
    QTextDocument,
)

from dataflow.storage.metadata import ProjectError

_STYLE_BLOCK_RE = re.compile(r"(<style\b[^>]*>)(.*?)(</style>)", re.IGNORECASE | re.DOTALL)


def require_gui_thread(
    missing_app_message="Report generation requires the DataFlow application or headless worker.",
):
    app = QGuiApplication.instance()
    if app is None:
        raise ProjectError(missing_app_message)
    if QThread.currentThread() != app.thread():
        raise ProjectError("PDF and chart rendering must run on the GUI thread.")


def _apply_style_font(html, family):
    escaped = family.replace("\\", "\\\\").replace('"', '\\"')
    css_family = f'"{escaped}"' if any(ch in family for ch in " ,;'\"") else escaped

    def _replace(match):
        head, body, tail = match.groups()
        return head + body.replace("Arial,sans-serif", css_family) + tail

    return _STYLE_BLOCK_RE.sub(_replace, html)


def report_font():
    require_gui_thread()
    # The Windows offscreen Qt plugin may not discover system fonts automatically.
    if "Arial" not in QFontDatabase.families():
        folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"):
            path = folder / filename
            if path.is_file():
                QFontDatabase.addApplicationFont(str(path))
    if "Arial" in QFontDatabase.families():
        return "Arial"
    families = QFontDatabase.families()
    if not families:
        raise ProjectError("No fonts are available for a readable PDF. Install a system font.")
    return families[0]


def write_pdf(path, html):
    require_gui_thread()
    family = report_font()
    writer = QPdfWriter(str(path))
    writer.setResolution(96)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(13, 15, 13, 15), QPageLayout.Unit.Millimeter)
    writer.setTitle("DataFlow report")
    document = QTextDocument()
    document.setDefaultFont(QFont(family, 10))
    document.setDocumentMargin(5)
    styled_html = _apply_style_font(html, family).replace("<thead>", "").replace("</thead>", "")
    document.setHtml(styled_html)
    document.setPageSize(QSizeF(writer.pageLayout().paintRectPixels(writer.resolution()).size()))
    document.print_(writer)
