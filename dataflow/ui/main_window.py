"""Desktop application shell and navigation."""

from pathlib import Path

from PySide6.QtCore import QSize, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dataflow import __version__
from dataflow.engine.demo import resource_samples, sales_steps
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.connection_page import ConnectionPage
from dataflow.ui.dashboard import DashboardPage
from dataflow.ui.datatime_page import DataTimePage
from dataflow.ui.icons import icon
from dataflow.ui.import_page import ImportPage
from dataflow.ui.join_page import JoinPage
from dataflow.ui.lineage_page import LineagePage
from dataflow.ui.overview import OverviewPage
from dataflow.ui.pages import PAGES
from dataflow.ui.pipeline_page import PipelinePage
from dataflow.ui.profile_page import ProfilePage
from dataflow.ui.projects import ProjectsPage
from dataflow.ui.reports_page import ReportsPage
from dataflow.ui.run_history import RunHistoryPage
from dataflow.ui.schedule_page import SchedulePage
from dataflow.ui.schema_guard_page import SchemaGuardPage
from dataflow.ui.sql_page import SqlPage
from dataflow.ui.theme import STYLESHEET
from dataflow.ui.workflow_page import WorkflowPage

NAV_GROUPS = (
    ("Workspace", ("overview", "projects", "datatime")),
    ("Prepare", ("import", "connections", "profile", "schema_guard", "joins", "pipelines", "workflow")),
    ("Run", ("history", "schedules")),
    ("Analyze", ("dashboard", "sql", "lineage", "reports")),
)
NAV_SECTIONS = {key: group for group, keys in NAV_GROUPS for key in keys}
DATA_PAGES = (
    "import",
    "connections",
    "workflow",
    "profile",
    "schema_guard",
    "datatime",
    "lineage",
    "joins",
    "pipelines",
    "history",
    "schedules",
    "dashboard",
    "sql",
    "reports",
)


class MainWindow(QMainWindow):
    """Own page navigation while keeping feature logic in separate widgets."""

    def __init__(self, store=None, default_workspace=None):
        super().__init__()
        if store is None:
            catalog_dir = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppLocalDataLocation
            )
            store = ProjectStore(Path(catalog_dir) / "catalog.sqlite")
        self.store = store
        if default_workspace is None:
            documents = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.DocumentsLocation
            )
            default_workspace = Path(documents or (Path.home() / "Documents")) / "DataFlow"
        self.default_workspace = Path(default_workspace)
        self.setWindowTitle("DataFlow")
        self.setWindowIcon(icon("logo", "#0b766b", 32))
        self.resize(1280, 800)
        self.setMinimumSize(940, 620)
        self.setStyleSheet(STYLESHEET)
        self._buttons = {}
        self._pages = {}
        self._scroll_areas = {}
        self._synced_projects = {}
        self.active_project = None
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self.current_page = "overview"

        root = QWidget()
        root.setObjectName("appRoot")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._make_sidebar())
        layout.addWidget(self._make_workspace(), 1)
        self.setCentralWidget(root)
        self.statusBar().setSizeGripEnabled(True)
        self.activity = QLabel("")
        self.activity.setObjectName("activityLabel")
        self.activity.setAccessibleName("Background operation status")
        self.activity_progress = QProgressBar()
        self.activity_progress.setRange(0, 0)
        self.activity_progress.setTextVisible(False)
        self.activity_progress.setFixedWidth(86)
        self.activity_progress.setAccessibleName("Background operation in progress")
        self.statusBar().addPermanentWidget(self.activity)
        self.statusBar().addPermanentWidget(self.activity_progress)
        self.activity_progress.hide()
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(150)
        self.activity_timer.timeout.connect(self._refresh_activity)
        self.activity_timer.start()
        self._synced_projects = {key: None for key in DATA_PAGES}
        self.set_active_project(self.store.active_project())
        self.navigate("overview")

    def _make_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(200)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 20, 16, 16)
        layout.setSpacing(4)

        brand = QWidget()
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(8, 0, 0, 0)
        brand_layout.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(icon("logo", "#0b766b", 32).pixmap(32, 32))
        logo.setFixedSize(32, 32)
        brand_layout.addWidget(logo)
        name = QLabel("DataFlow")
        name.setObjectName("appTitle")
        brand_layout.addWidget(name)
        brand_layout.addStretch()
        layout.addWidget(brand)
        layout.addSpacing(16)

        for group, keys in NAV_GROUPS:
            heading = QLabel(group)
            heading.setObjectName("navGroup")
            layout.addWidget(heading)
            for key in keys:
                button = QPushButton(PAGES[key].title.replace("&", "&&"))
                button.setObjectName(f"nav_{key}")
                button.setAccessibleName(PAGES[key].title)
                button.setToolTip(PAGES[key].description)
                button.setProperty("role", "nav")
                button.setCheckable(True)
                button.setIcon(icon(key, "#abbdd1"))
                button.setIconSize(QSize(18, 18))
                button.setMinimumHeight(32)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _checked=False, page=key: self.navigate(page))
                self._buttons[key] = button
                self._nav_group.addButton(button)
                layout.addWidget(button)
            layout.addSpacing(8)

        layout.addStretch()
        scroll = QScrollArea()
        scroll.setObjectName("sidebarScroll")
        scroll.setFixedWidth(216)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(sidebar)
        scroll.viewport().setStyleSheet("background: #1b2634;")
        return scroll

    def _make_workspace(self):
        workspace = QWidget()
        workspace.setObjectName("workspace")
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        toolbar = QFrame()
        toolbar.setObjectName("toolbar")
        toolbar.setFixedHeight(56)
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(28, 0, 28, 0)
        bar.setSpacing(8)
        self.section_label = QLabel()
        self.section_label.setObjectName("breadcrumbParent")
        bar.addWidget(self.section_label)
        separator = QLabel("›")
        separator.setObjectName("breadcrumbParent")
        bar.addWidget(separator)
        self.page_title = QLabel()
        self.page_title.setObjectName("breadcrumbCurrent")
        bar.addWidget(self.page_title, alignment=Qt.AlignmentFlag.AlignVCenter)
        bar.addStretch()
        self.project_label = QPushButton("No project open")
        self.project_label.setObjectName("projectIndicator")
        self.project_label.setIcon(icon("projects", "#17675e", 16))
        self.project_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.project_label.clicked.connect(lambda: self.navigate("projects"))
        self.project_label.setMaximumWidth(250)
        bar.addWidget(self.project_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(toolbar)

        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        self._pages = {
            "overview": OverviewPage(
                self.navigate, self.open_source_profile, self.open_pipeline, self.try_sample
            ),
            "projects": ProjectsPage(
                self.store, self.default_workspace, self.navigate, self.set_active_project
            ),
            "connections": ConnectionPage(),
            "workflow": WorkflowPage(),
            "import": ImportPage(self.navigate, self.open_source_profile),
            "profile": ProfilePage(self.navigate, self.open_quality_draft),
            "schema_guard": SchemaGuardPage(),
            "datatime": DataTimePage(),
            "lineage": LineagePage(),
            "joins": JoinPage(self.navigate),
            "pipelines": PipelinePage(self.navigate, self.start_pipeline),
            "history": RunHistoryPage(
                self.navigate,
                lambda run_id: self.open_run_page("dashboard", run_id),
                lambda run_id: self.open_run_page("reports", run_id),
                lambda: "schedules" in self._pages and self._pages["schedules"].busy,
            ),
            "schedules": SchedulePage(
                self.store,
                lambda: any(
                    self._pages[key].busy for key in DATA_PAGES
                    if key != "schedules" and key in self._pages
                ),
                self._schedule_changed,
            ),
            "dashboard": DashboardPage(self.navigate),
            "sql": SqlPage(),
            "reports": ReportsPage(),
        }
        self._pages["history"].runs_changed.connect(self._refresh_overview)
        for key, content in self._pages.items():
            scroll = QScrollArea()
            scroll.setObjectName(f"scroll_{key}")
            scroll.viewport().setObjectName("pageViewport")
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setWidget(content)
            self._scroll_areas[key] = scroll
            self.stack.addWidget(scroll)
        layout.addWidget(self.stack, 1)
        return workspace

    def _sync_page_project(self, key):
        page = self._pages[key]
        current_id = self.active_project.project_id if self.active_project else None
        changed = self._synced_projects.get(key) != current_id
        if changed or page.project != self.active_project:
            page.set_project(self.active_project)
            self._synced_projects[key] = current_id
        return changed

    def set_active_project(self, project):
        self.active_project = project
        name = project.name if project else "No project open"
        # The full name remains available on hover and on the overview.
        display_name = self.project_label.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideRight, 205
        )
        self.project_label.setText(display_name.replace("&", "&&"))
        self.project_label.setAccessibleName(f"Open Projects. Current project: {name}")
        self.project_label.setToolTip(f"Open Projects · {name}")
        self._pages["overview"].set_active_project(project)
        if self.current_page in DATA_PAGES:
            self._sync_page_project(self.current_page)

    def navigate(self, key, run_id=None):
        """Select the registered page and synchronize navigation and breadcrumb."""
        if key not in self._pages:
            raise ValueError(f"Unknown page: {key}")
        if key == "projects" and any(self._pages[k].busy for k in DATA_PAGES):
            self._buttons[self.current_page].setChecked(True)
            self.statusBar().showMessage(
                "Wait for the active run or export before switching projects.", 5000
            )
            return
        self.current_page = key
        if key == "projects":
            self._pages["projects"].refresh()
        elif key == "overview":
            active_id = self.store.active_project_id()
            current_id = self.active_project.project_id if self.active_project else None
            if active_id != current_id:
                self.set_active_project(self.store.active_project())
            self._refresh_overview()
        elif key in DATA_PAGES:
            active_id = self.store.active_project_id()
            current_id = self.active_project.project_id if self.active_project else None
            if active_id != current_id:
                self.set_active_project(self.store.active_project())
            synced_now = self._sync_page_project(key)
            page = self._pages[key]
            if not page.busy and (not synced_now or key == "dashboard" or run_id is not None):
                if key in ("dashboard", "reports", "history"):
                    page.refresh_sources(run_id)
                else:
                    page.refresh_sources()
        self.stack.setCurrentWidget(self._scroll_areas[key])
        title = PAGES[key].title
        self.section_label.setText(NAV_SECTIONS[key])
        self.page_title.setText(title)
        self.page_title.setMinimumWidth(self.page_title.sizeHint().width())
        self.page_title.setToolTip(title)
        self._buttons[key].setChecked(True)
        if self.focusWidget() in self._buttons.values():
            self._buttons[key].setFocus(Qt.FocusReason.OtherFocusReason)
        for name, button in self._buttons.items():
            button.setIcon(icon(name, "#9debd8" if name == key else "#abbdd1"))
        self.statusBar().showMessage(f"DataFlow {__version__}")

    def _refresh_activity(self):
        active = [PAGES[k].title for k in DATA_PAGES if self._pages[k].busy]
        self.activity.setText("Working: " + ", ".join(active) if active else "")
        self.activity_progress.setVisible(bool(active))

    def closeEvent(self, event):
        if any(self._pages[key].busy for key in DATA_PAGES):
            self.statusBar().showMessage(
                "A data operation is running. Close after it finishes.", 5000
            )
            event.ignore()
            return
        self.activity_timer.stop()
        schedules = self._pages.get("schedules")
        if schedules is not None:
            schedules.wait_probe()
        super().closeEvent(event)

    def open_source_profile(self, source_id):
        self.navigate("profile")
        page = self._pages["profile"]
        if source_id and not page.busy:
            index = page.selection.findData(source_id)
            if index >= 0:
                page.selection.setCurrentIndex(index)

    def open_pipeline(self, version_id):
        self.navigate("pipelines")
        page = self._pages["pipelines"]
        if not page.busy:
            index = page.saved.findData(version_id)
            if index >= 0:
                page.saved.setCurrentIndex(index)

    def open_quality_draft(self, source_id, steps):
        self.navigate("pipelines")
        if not self._pages["pipelines"].busy:
            self._pages["pipelines"].load_quality_draft(source_id, steps)

    def try_sample(self, _=None):
        if self.active_project or any(self._pages[key].busy for key in DATA_PAGES):
            return
        try:
            sample = (resource_samples() / "sales.csv").read_bytes()
            project = self.store.create_project("Sample sales", "", self.default_workspace)
            path = project.workspace / "sample-sales.csv"
            with path.open("xb") as stream:
                stream.write(sample)
            options = ReadOptions()
            source = SourceStore(project).save(
                path, options, fingerprint(path), preview_dataset(path, options).columns
            )
            version = PipelineStore(project).save("Sales cleanup", source.source_id, sales_steps())
        except (OSError, ValueError, RuntimeError) as exc:
            self.navigate("overview")
            QMessageBox.warning(self, "Could not create the sample project", str(exc))
            return
        self.start_pipeline(version.version_id)

    def start_pipeline(self, version_id):
        if self._pages["schedules"].busy:
            self.statusBar().showMessage(
                "A scheduled run is active; wait before starting a manual run.", 5000
            )
            return
        self.navigate("history")
        self._pages["history"].start_version(version_id)

    def open_run_page(self, key, run_id):
        self.navigate(key, run_id)

    def _refresh_overview(self):
        if self.current_page == "overview":
            self._pages["overview"].refresh()

    def _schedule_changed(self, finished, notify=True, work_done=True):
        history = self._pages["history"]
        current_id = self.active_project.project_id if self.active_project else None
        if (
            finished
            and work_done
            and not history.busy
            and (self.current_page == "history" or self._synced_projects.get("history") == current_id)
        ):
            history.refresh_sources()
        if finished and work_done:
            self._refresh_overview()
        history.update_controls()
        if notify:
            self.statusBar().showMessage(
                "Scheduled execution finished." if finished else "Scheduled execution in progress.", 5000
            )
