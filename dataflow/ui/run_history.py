"""Background execution, cooperative cancellation and persisted run inspection."""

from threading import Event

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QProgressBar, QTabWidget, QVBoxLayout

from dataflow.engine.runner import execute
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class RunTask(QThread):
    started_run = Signal(str)
    step = Signal(object)
    publishing = Signal()
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, project, version_id, parent=None):
        super().__init__(parent)
        self.project = project
        self.version_id = version_id
        self.cancel = Event()

    def run(self):
        try:
            result = execute(
                self.project,
                self.version_id,
                is_cancelled=self.cancel.is_set,
                on_step=self.step.emit,
                on_started=self.started_run.emit,
                on_publishing=self.publishing.emit,
            )
        except Exception as exc:  # noqa: BLE001 - worker boundary
            self.failed.emit(str(exc))
        else:
            self.result.emit(result)


class RunHistoryPage(DataPage):
    runs_changed = Signal()

    def __init__(self, navigate, view_dashboard, view_reports, external_busy=lambda: False):
        super().__init__(PAGES["history"])
        self.runs = []
        self.workflow_runs = []
        self.logs = []
        self.run_id = None
        self.external_busy = external_busy
        top = QHBoxLayout()
        top.setSpacing(16)
        execution = card()
        l = QVBoxLayout(execution)
        l.setContentsMargins(20, 20, 20, 20)
        l.addWidget(label("Run a pipeline", "sectionHeading"))
        self.versions = QComboBox()
        self.versions.setObjectName("runVersion")
        l.addLayout(fields(("Saved version", self.versions)))
        row = QHBoxLayout()
        self.start = make_button("Run pipeline", "startRun", self._start, primary=True)
        self.cancel = make_button("Cancel run", "cancelRun", self._cancel)
        row.addWidget(self.start)
        row.addWidget(self.cancel)
        row.addStretch()
        l.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        l.addWidget(label("Current execution progress", "cardText"))
        l.addWidget(self.progress)
        l.addWidget(self.notice)
        l.addStretch()
        top.addWidget(execution, 1)
        history = card()
        l = QVBoxLayout(history)
        l.setContentsMargins(20, 20, 20, 20)
        l.addWidget(label("Inspect a run", "sectionHeading"))
        self.selection = QComboBox()
        self.selection.setObjectName("runSelection")
        l.addLayout(fields(("Run", self.selection)))
        self.summary = label("Select a run", "cardText", True)
        l.addWidget(self.summary)
        row = QHBoxLayout()
        self.dashboard = make_button(
            "View dashboard", "runDashboard", lambda: view_dashboard(self.selection.currentData())
        )
        self.reports = make_button(
            "Export results", "runReports", lambda: view_reports(self.selection.currentData())
        )
        row.addWidget(self.dashboard)
        row.addWidget(self.reports)
        row.addStretch()
        l.addLayout(row)
        l.addStretch()
        top.addWidget(history, 1)
        self.content.addLayout(top)
        tabs = QTabWidget()
        tabs.setAccessibleName("Run details")
        for title, detail, attr, table_name in [
            ("Step log", "Execution steps in order", "log_table", "stepLog"),
            ("Accepted data", "First 100 accepted rows", "clean_table", "cleanPreview"),
            ("Review records", "First 100 matching review events", "review_table", "reviewPreview"),
        ]:
            section = card()
            sl = QVBoxLayout(section)
            sl.setContentsMargins(20, 20, 20, 20)
            sl.addWidget(label(detail, "cardText"))
            if attr == "review_table":
                self.review_filter = QComboBox()
                self.review_filter.addItem("All reasons", None)
                self.review_filter.currentIndexChanged.connect(self._show_review)
                sl.addWidget(self.review_filter)
            table = data_table(table_name, 190)
            setattr(self, attr, table)
            sl.addWidget(table)
            tabs.addTab(section, title)
        self.content.addWidget(tabs)
        self.content.addStretch()
        self.selection.currentIndexChanged.connect(self._show)
        self.versions.currentIndexChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.run_id = None
        self.logs = []
        self.runs = []
        self.workflow_runs = []
        self.pipeline_versions = []
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.notice.clear()
        self.refresh_sources()

    def refresh_sources(self, selected=None):
        if self.busy:
            return
        prior = self.versions.currentData()
        selected = selected or self.selection.currentData()
        self.versions.blockSignals(True)
        self.selection.blockSignals(True)
        self.versions.clear()
        self.selection.clear()
        self.versions.addItem("Select saved pipeline version", None)
        self.selection.addItem("Select run", None)
        try:
            self.pipeline_versions = (
                PipelineStore(self.project).list_versions() if self.project else []
            )
            self.runs = AnalyticsStore(self.project).list_runs() if self.project else []
            for v in self.pipeline_versions:
                self.versions.addItem(f"{v.name} · v{v.version_no}", v.version_id)
            for r in self.runs:
                self.selection.addItem(
                    f"{r.name} v{r.version_no} · {r.status} · {r.started_at[:19]} · {r.run_id[:6]}",
                    r.run_id,
                )
            self.workflow_runs = WorkflowStore(self.project).history() if self.project else []
            workflow_names = {v.version_id: f"{v.name} v{v.version_no}" for v in WorkflowStore(self.project).list_versions()} if self.project else {}
            for wf in self.workflow_runs:
                self.selection.addItem(f"Workflow: {workflow_names.get(wf['version_id'], wf['version_id'])} - {wf['status']} - {wf['created_at'][:19]}", wf["run_id"])
            self.versions.setCurrentIndex(
                max(0, self.versions.findData(prior)) or (1 if self.pipeline_versions else 0)
            )
            self.selection.setCurrentIndex(
                max(0, self.selection.findData(selected)) or (1 if self.runs or self.workflow_runs else 0)
            )
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))
        finally:
            self.versions.blockSignals(False)
            self.selection.blockSignals(False)
        self._show()

    def _start(self):
        self.start_version(self.versions.currentData())

    def start_version(self, version_id):
        if self.busy or self.external_busy() or not self.project or not version_id:
            return
        version = next((v for v in self.pipeline_versions if v.version_id == version_id), None)
        if not version:
            self.notice.setText("Save a pipeline version first.")
            return
        self.versions.setCurrentIndex(self.versions.findData(version_id))
        self.run_id = None
        self.logs = []
        self.progress.setRange(0, len(version.steps))
        self.progress.setValue(0)
        fill_table(self.log_table, (), ())
        fill_table(self.clean_table, (), ())
        fill_table(self.review_table, (), ())
        self.notice.setText("Extracting and validating source…")
        self.summary.setText("Running…")
        self.task = RunTask(self.project, version_id, self)
        self.task.started_run.connect(lambda run_id: setattr(self, "run_id", run_id))
        self.task.step.connect(self._step)
        self.task.publishing.connect(self._publishing)
        self.task.result.connect(self._done)
        self.task.failed.connect(
            lambda message: self.notice.setText("Run could not finish: " + message)
        )
        self.task.finished.connect(self._finished)
        self.update_controls()
        self.task.start()

    def _step(self, log):
        self.logs.append(log)
        self.progress.setValue(len(self.logs))
        self.notice.setText(f"{log.step_id}: {log.rows_in} → {log.rows_out} rows")
        fill_table(
            self.log_table,
            ("Step", "Rule", "Status", "In", "Out", "Excluded", "Flags"),
            [
                (s.step_id, s.operation, s.status, s.rows_in, s.rows_out, s.excluded, s.flagged)
                for s in self.logs
            ],
        )

    def _done(self, run):
        self.run_id = run.run_id
        self.progress.setRange(0, max(1, len(self.logs)))
        self.progress.setValue(len(self.logs))
        self.notice.setText(f"Run {run.status}." + (" " + run.error if run.error else ""))

    def _publishing(self):
        self.progress.setRange(0, 0)
        if not self.task.cancel.is_set():
            self.notice.setText("Publishing results and audit records…")

    def _finished(self):
        task, self.task = self.task, None
        task.deleteLater()
        self.refresh_sources(self.run_id)
        self.update_controls()
        self.runs_changed.emit()

    def _cancel(self):
        if self.task:
            self.task.cancel.set()
            self.notice.setText("Cancellation requested; stopping at next checkpoint.")
            self.cancel.setEnabled(False)

    def _show(self, *_):
        if self.busy:
            return
        for table in (self.log_table, self.clean_table, self.review_table):
            fill_table(table, (), ())
        self.review_filter.blockSignals(True)
        self.review_filter.clear()
        self.review_filter.addItem("All reasons", None)
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        workflow = next((r for r in self.workflow_runs if r["run_id"] == self.selection.currentData()), None)
        if workflow:
            self.summary.setText(f"Workflow {workflow['status']} - {len(workflow['outputs'])} outputs" + (f" - {workflow['error']}" if workflow["error"] else ""))
            fill_table(self.log_table, ("Node", "Kind", "Input rows", "Output rows", "ms"),
                       [(log["name"], log["kind"], str(log["rows_in"]), log["rows_out"], round(log["elapsed_ms"], 2)) for log in workflow["logs"].values()])
            fill_table(self.clean_table, ("Output", "Rows", "Managed file", "Publication"),
                       [(o["name"], o["rows"], o["path"], o.get("publication", "Local")) for o in workflow["outputs"].values()])
            fill_table(self.review_table, ("Node", "Issue"), [(log["name"], str(issue)) for log in workflow["logs"].values() for issue in log.get("issues", []) + log.get("review", [])][:100])
            self.review_filter.blockSignals(False)
            self.update_controls()
            return
        self.summary.setText(
            "No run selected"
            if not run
            else f"{run.status.title()} · {run.source} · Input {run.input_count if run.input_count is not None else '—'} · Accepted {run.accepted if run.accepted is not None else '—'} · Excluded {run.excluded if run.excluded is not None else '—'} · Flagged {run.flagged if run.flagged is not None else '—'}"
            + (f" · {run.error}" if run.error else "")
        )
        if run:
            try:
                store = AnalyticsStore(self.project)
                fill_table(
                    self.log_table,
                    (
                        "Step",
                        "Rule",
                        "Status",
                        "In",
                        "Out",
                        "Excluded",
                        "Flags",
                        "Filtered",
                        "ms",
                        "Notes",
                    ),
                    store.logs(run.run_id),
                )
                if run.status == "completed":
                    scores = store.quality_scores(run.run_id)
                    if scores:
                        before, after = (scores[k]["score"] for k in ("before", "after"))
                        display = lambda score: f"{score:.1f}%" if score is not None else "N/A"
                        self.summary.setText(self.summary.text() + f" · Quality {display(before)} → {display(after)}")
                    fill_table(self.clean_table, run.columns, store.clean(run.run_id, 100))
                    for code in store.review_codes(run.run_id):
                        self.review_filter.addItem(code, code)
                    self._show_review()
            except Exception as exc:  # noqa: BLE001 - UI error boundary
                self.notice.setText(str(exc))
        self.review_filter.blockSignals(False)
        self.update_controls()

    def _show_review(self, *_):
        if self.busy:
            return
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        if not run or run.status != "completed":
            return
        try:
            fill_table(
                self.review_table,
                (
                    "Row",
                    "Step",
                    "Code",
                    "Reason",
                    "Excluded",
                    "Column",
                    "Related row",
                    "Original values",
                    "Working values",
                ),
                AnalyticsStore(self.project).review(
                    run.run_id, 100, code=self.review_filter.currentData()
                ),
            )
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        self.versions.setEnabled(enabled)
        self.selection.setEnabled(enabled)
        self.start.setEnabled(
            enabled and not self.external_busy() and self.versions.currentData() is not None
        )
        self.cancel.setEnabled(self.busy and not self.task.cancel.is_set())
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        self.review_filter.setEnabled(enabled and run is not None and run.status == "completed")
        for b in (self.dashboard, self.reports):
            b.setEnabled(enabled and run is not None and run.status == "completed")
