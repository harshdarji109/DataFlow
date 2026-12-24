"""The active project's latest results, activity, and saved assets."""

from PySide6.QtWidgets import QFrame, QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.pages import PAGES, Page, action, card, label
from dataflow.ui.run_review import RunReviewDialog


def _section(layout, title=None, *, padding=20):
    frame = card()
    body = QVBoxLayout(frame)
    body.setContentsMargins(padding, padding, padding, padding)
    body.setSpacing(8)
    if title:
        body.addWidget(label(title, "sectionHeading"))
    layout.addWidget(frame)
    return body


class OverviewPage(Page):
    def __init__(self, navigate, open_source, open_pipeline, try_sample):
        super().__init__(PAGES["overview"], show_heading=False)
        self.setObjectName("overviewPage")
        self.navigate = navigate
        self.open_source = open_source
        self.open_pipeline = open_pipeline
        self.project = self.run = self.source = self.version = None

        header = QHBoxLayout()
        title = QVBoxLayout()
        title.setSpacing(4)
        self.title = label("", "pageHeading", True)
        self.subtitle = label("", "cardText", True)
        title.addWidget(self.title)
        title.addWidget(self.subtitle)
        header.addLayout(title, 1)
        self.projects = action("Open projects", "openProjectsButton", "projects", navigate, True)
        self.sample = action("Try sample project", "trySampleProject", None, try_sample, True)
        self.review = action("Review excluded rows", "reviewExcludedRows", None, self._review, True)
        header.addWidget(self.projects)
        header.addWidget(self.sample)
        header.addWidget(self.review)
        self.content.addLayout(header)

        main = QHBoxLayout()
        main.setSpacing(16)
        latest = _section(main, padding=24)
        main.setStretch(0, 2)
        latest.addWidget(label("Latest completed run", "cardText"))
        self.run_title = label("", "projectHeading", True)
        self.run_detail = label("", "cardText", True)
        latest.addWidget(self.run_title)
        latest.addWidget(self.run_detail)

        self.results = QFrame()
        result_body = QVBoxLayout(self.results)
        result_body.setContentsMargins(0, 8, 0, 0)
        result_body.setSpacing(12)
        metrics = QHBoxLayout()
        self.metrics = []
        for caption in ("Input rows", "Accepted", "Excluded"):
            metric = QVBoxLayout()
            metric.setSpacing(2)
            value = label("", "overviewMetric")
            metric.addWidget(value)
            metric.addWidget(label(caption, "cardText"))
            metrics.addLayout(metric, 1)
            self.metrics.append(value)
        result_body.addLayout(metrics)
        self.balance = QProgressBar()
        self.balance.setObjectName("overviewRowBalance")
        self.balance.setFixedHeight(10)
        self.balance.setTextVisible(False)
        result_body.addWidget(self.balance)
        latest.addWidget(self.results)
        latest.addStretch()
        self.run_action = action("Open run details", "overviewRunDetails", None, self._open_run)
        latest.addWidget(self.run_action)

        activity = _section(main, "Project activity")
        main.setStretch(1, 1)
        self.activity = []
        for _ in range(3):
            title = label("", "cardHeading", True)
            detail = label("", "cardText", True)
            activity.addWidget(title)
            activity.addWidget(detail)
            self.activity.append((title, detail))
        activity.addStretch()
        self.content.addLayout(main)

        assets = _section(self.content, "Project files and pipelines")
        assets_row = QHBoxLayout()
        assets_row.setSpacing(24)
        self.assets = []
        for name, button_text, target, callback in (
            ("Source", "Import data", "import", self._open_source),
            ("Pipeline", "View pipelines", "pipelines", self._open_pipeline),
        ):
            entry = QWidget()
            row = QHBoxLayout(entry)
            row.setContentsMargins(0, 4, 0, 0)
            row.setSpacing(12)
            captions = QVBoxLayout()
            captions.setSpacing(4)
            captions.addWidget(label(name, "cardText"))
            title = label("", "cardHeading", True)
            detail = label("", "cardText", True)
            button = action(button_text, f"open_{target}", target, callback)
            captions.addWidget(title)
            captions.addWidget(detail)
            row.addLayout(captions, 1)
            row.addWidget(button)
            assets_row.addWidget(entry, 1)
            self.assets.append((title, detail, button))
        assets.addLayout(assets_row)
        self.content.addStretch()

    def set_active_project(self, project):
        self.project = project

    def refresh(self):
        self.run = self.source = self.version = None
        recent = []
        project = self.project
        error = ""
        if project:
            try:
                store = AnalyticsStore(project)
                recent = store.list_runs(limit=3)
                self.run = next((run for run in recent if run.status == "completed"), None)
                if self.run is None and len(recent) == 3:
                    self.run = next(iter(store.list_runs(status="completed", limit=1)), None)
            except Exception as exc:  # noqa: BLE001 - project data display boundary
                error = str(exc)
            try:
                self.source = next(iter(SourceStore(project).list_sources()), None)
                versions = PipelineStore(project).list_versions()
                self.version = max(versions, key=lambda version: version.created_at, default=None)
            except Exception as exc:  # noqa: BLE001 - project data display boundary
                error = error or str(exc)

        self.title.setText(project.name if project else "No project open")
        self.subtitle.setText(
            "Local project" if project else "Open a project to see its latest run."
        )
        self.subtitle.setToolTip(str(project.workspace) if project else "")
        self.projects.setVisible(project is None)
        self.sample.setVisible(project is None)
        self.review.setVisible(self.run is not None)
        self.run_action.setVisible(self.run is not None)
        self.results.setVisible(self.run is not None)
        if self.run:
            run = self.run
            self.run_title.setText(run.name)
            self.run_detail.setText(f"{run.source} · Pipeline version {run.version_no}")
            for widget, value in zip(self.metrics, (run.input_count, run.accepted, run.excluded)):
                widget.setText(f"{value:,}")
            self.balance.setVisible(bool(run.input_count))
            if run.input_count:
                self.balance.setRange(0, 1000)
                self.balance.setValue(round(run.accepted * 1000 / run.input_count))
                self.balance.setAccessibleName(
                    f"{run.accepted:,} accepted rows, {run.excluded:,} excluded rows"
                )
        else:
            self.run_title.setText("No completed runs")
            self.run_detail.setText(
                error
                or (
                    "Run a saved pipeline to see its results."
                    if project
                    else "Your latest completed run will appear here."
                )
            )

        source, version = self.source, self.version
        entries = []
        for run in recent:
            detail = (
                f"{run.accepted:,} accepted · {run.excluded:,} excluded"
                if run.status == "completed"
                else run.source
            )
            entries.append((f"{run.name} · {run.status.title()}", detail))
        if version:
            entries.append(("Saved pipeline", f"{version.name} · Version {version.version_no}"))
        if source:
            entries.append(("Saved source", source.title))
        if not entries:
            entries.append(("No project activity yet", ""))
        for index, (title, detail) in enumerate(self.activity):
            name, description = entries[index] if index < len(entries) else ("", "")
            title.setVisible(bool(name))
            detail.setVisible(bool(description))
            title.setText(name)
            detail.setText(description)

        (title, detail, button), (pipeline_title, pipeline_detail, pipeline_button) = self.assets
        title.setText(source.title if source else "No saved source")
        detail.setText(f"{len(source.columns):,} columns" if source else "Import a data file")
        button.setText("Open data profile" if source else "Import data")
        pipeline_title.setText(version.name if version else "No saved pipeline")
        pipeline_detail.setText(
            f"Saved version {version.version_no}" if version else "Build a pipeline"
        )
        pipeline_button.setText("Open pipeline" if version else "View pipelines")

    def _open_source(self, page):
        if self.source:
            self.open_source(self.source.source_id)
        else:
            self.navigate(page)

    def _open_pipeline(self, page):
        if self.version:
            self.open_pipeline(self.version.version_id)
        else:
            self.navigate(page)

    def _open_run(self, _):
        if self.run:
            self.navigate("history", self.run.run_id)

    def _review(self, _):
        if self.project and self.run:
            RunReviewDialog(AnalyticsStore(self.project), self.run, self).open()
