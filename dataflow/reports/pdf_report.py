"""Print the same escaped report document to a paginated A4 PDF."""

import os
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF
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


def report_font():
    if QGuiApplication.instance() is None:
        raise ProjectError(
            "Report generation requires the DataFlow application or headless worker."
        )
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
    family = report_font()
    writer = QPdfWriter(str(path))
    writer.setResolution(96)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(13, 15, 13, 15), QPageLayout.Unit.Millimeter)
    writer.setTitle("DataFlow report")
    document = QTextDocument()
    document.setDefaultFont(QFont(family, 10))
    document.setDocumentMargin(5)
    document.setHtml(
        html.replace("Arial,sans-serif", family).replace("<thead>", "").replace("</thead>", "")
    )
    document.setPageSize(QSizeF(writer.pageLayout().paintRectPixels(writer.resolution()).size()))
    document.print_(writer)
