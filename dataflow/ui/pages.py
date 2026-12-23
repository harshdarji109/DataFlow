"""Page registry, overview and honest placeholders for future features."""

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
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
    empty_title: str = ""
    empty_detail: str = ""


PAGES = {
    "overview": PageInfo("Overview", "Manage your data projects and processing workflows."),
    "projects": PageInfo(
        "Projects",
        "Organize datasets, pipelines and results in local workspaces.",
    ),
    "import": PageInfo(
        "Import data",
        "Connect structured data sources and inspect their contents.",
        "Data import is coming next",
        "CSV and Excel import will be available in the ingestion phases.",
    ),
    "profile": PageInfo(
        "Data profile",
        "Understand the structure and quality of your datasets.",
        "No dataset to profile",
        "Inspect missing values, duplicate rows and data types once data import is available.",
    ),
    "joins": PageInfo("Dataset joins", "Combine two saved datasets and inspect key conflicts."),
    "pipelines": PageInfo(
        "Pipelines",
        "Build reusable rules to clean, validate and transform your data.",
        "Pipeline engine ready",
        "The processing rules and pipeline runner are implemented. The desktop pipeline editor and run controls will be introduced in Stage D.",
    ),
    "history": PageInfo(
        "Run history",
        "Review pipeline execution, results and rejected records.",
        "No completed runs",
        "Run history will become available once pipeline execution and storage are implemented.",
    ),
    "schedules": PageInfo("Schedules", "Schedule saved pipeline versions and review automatic runs."),
    "dashboard": PageInfo(
        "Dashboard",
        "Explore processed datasets through interactive charts and summaries.",
        "No analytical results yet",
        "Dashboards will use actual processed data after the analytics engine is implemented.",
    ),
    "reports": PageInfo(
        "Reports & exports",
        "Export cleaned data, review records and quality reports.",
        "No reports to export",
        "Report generation and file export will be available after pipeline execution.",
    ),
}


def label(text, role, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


def action(text, name, page, navigate, primary=False):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setProperty("role", "primary" if primary else "secondary")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setMinimumHeight(39)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.clicked.connect(lambda: navigate(page))
    return button


def card():
    frame = QFrame()
    frame.setObjectName("card")
    return frame


def icon_tile(key, size=48):
    tile = QLabel()
    tile.setObjectName("iconTile")
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setFixedSize(size, size)
    tile.setPixmap(icon(key, "#00786f", 24).pixmap(QSize(24, 24)))
    return tile


class Page(QWidget):
    """Common page width, scroll behavior and typography."""

    def __init__(self, page):
        super().__init__()
        self.setObjectName("page")
        self.setProperty("role", "pageSurface")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(32, 30, 32, 36)
        outer.setSpacing(0)
        body = QWidget()
        body.setObjectName("pageBody")
        body.setMaximumWidth(1150)
        self.content = QVBoxLayout(body)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(16)
        self.content.addWidget(label(page.title, "pageHeading"))
        self.content.addWidget(label(page.description, "pageDescription", True))
        self.content.addSpacing(5)
        outer.addWidget(body, 1)
        outer.addStretch(0)


class OverviewPage(Page):
    def __init__(self, navigate):
        super().__init__(PAGES["overview"])
        self.setObjectName("overviewPage")

        project = QFrame()
        project.setObjectName("projectCard")
        project_layout = QHBoxLayout(project)
        project_layout.setContentsMargins(24, 26, 24, 26)
        project_layout.setSpacing(18)
        project_layout.addWidget(icon_tile("projects", 56), alignment=Qt.AlignmentFlag.AlignTop)
        project_text = QVBoxLayout()
        project_text.setSpacing(8)
        project_text.addWidget(label("CURRENT PROJECT", "eyebrow"))
        self.active_title = label("No project open", "projectHeading", True)
        project_text.addWidget(self.active_title)
        self.active_detail = label(
            "A project keeps data sources, processing rules and results together.",
            "cardText",
            True,
        )
        project_text.addWidget(self.active_detail)
        project_layout.addLayout(project_text, 1)
        project_layout.addWidget(
            action("Go to projects", "openProjectsButton", "projects", navigate, True),
            alignment=Qt.AlignmentFlag.AlignVCenter,
        )
        self.content.addWidget(project)
        self.content.addSpacing(12)

        self.content.addWidget(label("Workflow", "sectionHeading"))
        self.content.addWidget(
            label("Explore the tools for preparing and analyzing structured data.", "cardText", True)
        )
        tiles = QGridLayout()
        tiles.setContentsMargins(0, 0, 0, 0)
        tiles.setSpacing(14)
        for index, (key, title, detail, button_text) in enumerate(
            (
                ("import", "Connect data", "Import CSV, Excel, JSON, Parquet or SQLite sources.", "Import data"),
                (
                    "pipelines",
                    "Prepare data",
                    "Create reusable cleaning and transformation steps.",
                    "View pipelines",
                ),
                (
                    "dashboard",
                    "Analyze results",
                    "Explore processed data and generate insights.",
                    "View dashboard",
                ),
            )
        ):
            frame = card()
            tile_layout = QVBoxLayout(frame)
            tile_layout.setContentsMargins(18, 20, 18, 18)
            tile_layout.setSpacing(12)
            tile_layout.addWidget(icon_tile(key))
            tile_layout.addWidget(label(title, "cardHeading", True))
            tile_layout.addWidget(label(detail, "cardText", True))
            tile_layout.addStretch()
            tile_layout.addWidget(action(button_text, f"open_{key}", key, navigate))
            tiles.addWidget(frame, 0, index)
            tiles.setColumnStretch(index, 1)
        self.content.addLayout(tiles)
        self.content.addStretch()

    def set_active_project(self, project):
        self.active_title.setText(project.name if project else "No project open")
        self.active_detail.setText(
            str(project.workspace)
            if project
            else "A project keeps data sources, processing rules and results together."
        )
        self.active_detail.setToolTip(str(project.workspace) if project else "")


class PlaceholderPage(Page):
    """Navigable placeholder until its actual functionality is approved."""

    def __init__(self, key, page, navigate):
        super().__init__(page)
        self.setObjectName(f"{key}Page")
        empty = card()
        layout = QVBoxLayout(empty)
        layout.setContentsMargins(36, 44, 36, 44)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(icon_tile(key, 60), alignment=Qt.AlignmentFlag.AlignHCenter)
        heading = label(page.empty_title, "emptyHeading", True)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)
        detail = label(page.empty_detail, "cardText", True)
        detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail.setMaximumWidth(520)
        layout.addWidget(detail, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(6)
        layout.addWidget(
            action("Go to projects", f"back_{key}", "projects", navigate),
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        self.content.addWidget(empty)
        self.content.addStretch()

