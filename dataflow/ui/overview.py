"""The active project's latest results, activity, and saved assets."""

from PySide6.QtWidgets import QFrame, QHBoxLayout, QProgressBar, QSizePolicy, QVBoxLayout

from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.pages import PAGES, Page, action, card, icon_tile, label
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

        hero = QFrame()
        hero.setObjectName("overviewHero")
        header = QVBoxLayout(hero)
        header.setContentsMargins(28, 24, 28, 26)
        header.setSpacing(6)
        self.title = label("", "overviewTitle", True)
        self.subtitle = label("", "overviewSubtitle", True)
        header.addWidget(self.title)
        header.addWidget(self.subtitle)
        self.start_actions = QFrame()
        actions = QHBoxLayout(self.start_actions)
        actions.setContentsMargins(0, 12, 0, 0)
        actions.setSpacing(10)
        self.projects = action("Open projects", "openProjectsButton", "projects", navigate, True)
        self.sample = action("Try sample project", "trySampleProject", None, try_sample)
        actions.addWidget(self.projects)
        actions.addWidget(self.sample)
        actions.addStretch()
        header.addWidget(self.start_actions)
        self.content.addWidget(hero)

        self.run_sections = QFrame()
        main = QHBoxLayout(self.run_sections)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(16)
        latest = _section(main, "Latest completed run")
        main.setStretch(0, 2)
        self.run_title = label("", "projectHeading", True)
        self.run_detail = label("", "cardText", True)
        latest.addWidget(self.run_title)
        latest.addWidget(self.run_detail)

        self.results = QFrame()
        result_body = QVBoxLayout(self.results)
        result_body.setContentsMargins(0, 8, 0, 0)
        result_body.setSpacing(12)
        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.metrics = []
        for caption, tone in (
            ("Input rows", "neutral"),
            ("Accepted", "accepted"),
            ("Excluded", "excluded"),
        ):
            tile = QFrame()
            tile.setObjectName("overviewMetricTile")
            tile.setProperty("tone", tone)
            metric = QVBoxLayout(tile)
            metric.setContentsMargins(10, 8, 10, 8)
            metric.setSpacing(0)
            value = label("", "overviewMetric")
            metric.addWidget(label(caption, "cardText"))
            metric.addWidget(value)
            metrics.addWidget(tile, 1)
            self.metrics.append(value)
        result_body.addLayout(metrics)
        self.balance = QProgressBar()
        self.balance.setObjectName("overviewRowBalance")
        self.balance.setFixedHeight(10)
        self.balance.setTextVisible(False)
        result_body.addWidget(self.balance)
        latest.addWidget(self.results)
        latest.addStretch()
        run_actions = QHBoxLayout()
        self.run_action = action(
            "Open run details", "overviewRunDetails", None, self._open_run, True
        )
        self.review = action("Review excluded rows", "reviewExcludedRows", None, self._review)
        run_actions.addWidget(self.run_action)
        run_actions.addWidget(self.review)
        run_actions.addStretch()
        latest.addLayout(run_actions)

        activity = _section(main, "Project activity")
        main.setStretch(1, 1)
        self.activity = []
        for _ in range(3):
            entry = QFrame()
            entry.setObjectName("activityEntry")
            body = QVBoxLayout(entry)
            body.setContentsMargins(10, 7, 10, 7)
            body.setSpacing(2)
            title = label("", "cardHeading", True)
            detail = label("", "cardText", True)
            body.addWidget(title)
            body.addWidget(detail)
            activity.addWidget(entry)
            self.activity.append((entry, title, detail))
        activity.addStretch()
        self.content.addWidget(self.run_sections)

        self.assets_heading = label("", "sectionHeading")
        self.content.addWidget(self.assets_heading)
        assets_row = QHBoxLayout()
        assets_row.setSpacing(16)
        self.assets = []
        for name, target, callback in (
            ("Data source", "import", self._open_source),
            ("Pipeline", "pipelines", self._open_pipeline),
        ):
            entry = _section(assets_row)
            entry.parentWidget().setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
            )
            assets_row.setStretch(assets_row.count() - 1, 1)
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(icon_tile(target, 40))
            captions = QVBoxLayout()
            captions.setSpacing(2)
            captions.addWidget(label(name, "cardHeading"))
            title = label("", "cardHeading", True)
            detail = label("", "cardText", True)
            button = action(PAGES[target].title, f"open_{target}", target, callback)
            captions.addWidget(title)
            captions.addWidget(detail)
            row.addLayout(captions, 1)
            entry.addLayout(row)
            entry.addStretch()
            buttons = QHBoxLayout()
            buttons.addWidget(button)
            buttons.addStretch()
            entry.addLayout(buttons)
            self.assets.append((title, detail, button))
        self.content.addLayout(assets_row)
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

        self.title.setText(project.name if project else "Welcome to DataFlow")
        self.subtitle.setText(
            project.description or "Review pipeline results and pick up where you left off."
            if project
            else "Open a project or try the sample to see how DataFlow cleans and validates data."
        )
        self.subtitle.setToolTip(str(project.workspace) if project else "")
        self.start_actions.setVisible(project is None)
        self.run_sections.setVisible(project is not None)
        self.assets_heading.setText(
            "Project files and pipelines" if project else "Explore the workflow"
        )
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
            self.run_detail.setText(error or "Run a saved pipeline to see its results.")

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
        for index, (entry, title, detail) in enumerate(self.activity):
            name, description = entries[index] if index < len(entries) else ("", "")
            entry.setVisible(bool(name))
            detail.setVisible(bool(description))
            title.setText(name)
            detail.setText(description)

        (title, detail, button), (pipeline_title, pipeline_detail, pipeline_button) = self.assets
        title.setVisible(project is not None)
        pipeline_title.setVisible(project is not None)
        title.setText(source.title if source else "No saved source")
        detail.setText(
            f"{len(source.columns):,} columns"
            if source
            else "Preview a data file and save it to your project."
        )
        button.setText("Open data profile" if source else "Import data")
        pipeline_title.setText(version.name if version else "No saved pipeline")
        pipeline_detail.setText(
            f"Saved version {version.version_no}"
            if version
            else "Build reusable rules to clean, validate, and transform your data."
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
