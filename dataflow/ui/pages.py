"""Page registry and shared desktop widgets."""

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from dataflow.ui.icons import icon


@dataclass(frozen=True)
class PageInfo:
    title: str
    description: str


PAGES = {
    "overview": PageInfo("Overview", "Review the latest run and open project files"),
    "projects": PageInfo("Projects", "Manage local workspaces for sources, pipelines, and results"),
    "import": PageInfo(
        "Import data",
        "Preview and save sources from CSV, XLSX, JSON, Parquet, or SQLite",
    ),
    "profile": PageInfo(
        "Data profile",
        "Inspect missing values, duplicates, and column types",
    ),
    "joins": PageInfo("Dataset joins", "Match two saved sources and inspect key conflicts"),
    "schema_guard": PageInfo("SchemaGuard", "Compare source revisions and identify affected pipelines"),
    "datatime": PageInfo("DataTime", "Capture, compare and restore historical datasets"),
    "lineage": PageInfo("Data Lineage", "Trace run records to source rows and transformation history"),
    "pipelines": PageInfo(
        "Pipelines",
        "Build and save rules to clean, validate, and transform a source",
    ),
    "workflow": PageInfo("Pipeline Studio", "Connect independent sources, rules, joins, append nodes and outputs"),
    "connections": PageInfo("Data Connect", "Browse databases, extract snapshots and publish datasets"),
    "history": PageInfo(
        "Run history",
        "Run a saved pipeline and inspect its step log, accepted rows, and exclusions",
    ),
    "schedules": PageInfo("Automation", "Schedule runs and process stable incoming files"),
    "dashboard": PageInfo(
        "Analytics Studio",
        "Save dashboards, filter, chart and drill into datasets and completed runs",
    ),
    "sql": PageInfo("SQL Workspace", "Query saved sources and completed results with read-only SQL"),
    "reports": PageInfo(
        "Reports & exports",
        "Save clean data, review records, or a quality report from a completed run",
    ),
}


def label(text, role, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


def make_button(text, name, callback, *, primary=False):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setProperty("role", "primary" if primary else "secondary")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setMinimumHeight(36)
    button.clicked.connect(callback)
    return button


def action(text, name, page, navigate, primary=False):
    button = make_button(text, name, lambda: navigate(page), primary=primary)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return button


def card():
    frame = QFrame()
    frame.setObjectName("card")
    return frame


def fields(*entries):
    """Lay out related controls with labels above them and equal widths."""
    row = QHBoxLayout()
    row.setSpacing(12)
    for text, widget in entries:
        column = QVBoxLayout()
        column.setSpacing(4)
        caption = label(text, "cardText")
        caption.setBuddy(widget)
        widget.setAccessibleName(text)
        if isinstance(widget, QComboBox):
            # The default size policy honors this minimum without a Qt resize timer.
            widget.setMinimumContentsLength(10)
        column.addWidget(caption)
        column.addWidget(widget)
        row.addLayout(column, 1)
    return row


def icon_tile(key, size=48):
    tile = QLabel()
    tile.setObjectName("iconTile")
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setFixedSize(size, size)
    tile.setPixmap(icon(key, "#52637a", 18).pixmap(QSize(18, 18)))
    return tile


class Page(QWidget):
    """Common page width, scroll behavior and typography."""

    def __init__(self, page, *, show_heading=True):
        super().__init__()
        self.setObjectName("page")
        self.setProperty("role", "pageSurface")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 32)
        outer.setSpacing(0)
        body = QWidget()
        body.setObjectName("pageBody")
        body.setMaximumWidth(1440)
        self.content = QVBoxLayout(body)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(16)
        if show_heading:
            header = QVBoxLayout()
            header.setSpacing(4)
            header.addWidget(label(page.title, "pageHeading"))
            header.addWidget(label(page.description, "pageDescription", True))
            self.content.addLayout(header)
        outer.addWidget(body, 1)
        outer.addStretch(0)

