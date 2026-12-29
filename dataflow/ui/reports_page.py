"""Export selected completed run and quality report through native file dialogs."""

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFileDialog, QHBoxLayout, QVBoxLayout

from dataflow.reports.exporters import export_run, validate_parquet_headers
from dataflow.reports.quality_report import finalize_quality_report, prepare_quality_report
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.dashboards import DashboardStore
from dataflow.storage.metadata import ProjectError
from dataflow.ui.data_widgets import DataPage
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class ReportsPage(DataPage):
    def __init__(self):
        super().__init__(PAGES["reports"])
        self.runs = []
        panel = card()
        l = QVBoxLayout(panel)
        l.setContentsMargins(20, 20, 20, 20)
        l.addWidget(label("Export completed results", "sectionHeading"))
        self.selection = QComboBox()
        self.selection.setObjectName("exportRun")
        self.kind = QComboBox()
        self.kind.addItems(["Clean dataset", "Review records", "Quality report"])
        self.kind.setObjectName("exportKind")
        self.format = QComboBox()
        self.format.setObjectName("exportFormat")
        l.addLayout(fields(("Completed run", self.selection)))
        l.addLayout(fields(("Contents", self.kind), ("File format", self.format)))
        self.comparison = QComboBox()
        self.dashboard = QComboBox()
        l.addLayout(
            fields(
                ("Compare with completed run (optional)", self.comparison),
                ("Include saved dashboard (optional)", self.dashboard),
            )
        )
        self.summary = label("", "cardText", True)
        l.addWidget(self.summary)
        self.export = make_button(
            "Choose location and export", "exportResults", self._export, primary=True
        )
        actions = QHBoxLayout()
        actions.addWidget(self.export)
        actions.addStretch()
        l.addLayout(actions)
        self.format_notice = label("", "cardText", True)
        l.addWidget(self.format_notice)
        l.addWidget(self.notice)
        layout = QHBoxLayout()
        layout.addWidget(panel, 2)
        guide = card()
        guide_layout = QVBoxLayout(guide)
        guide_layout.setContentsMargins(16, 16, 16, 16)
        guide_layout.addWidget(label("Choosing an export", "sectionHeading"))
        guide_layout.addWidget(
            label(
                "CSV preserves raw text; use XLSX for spreadsheet-safe text cells. Quality reports include counts and step history, not raw review values.",
                "cardText",
                True,
            )
        )
        guide_layout.addStretch()
        layout.addWidget(guide, 1)
        self.content.addLayout(layout)
        self.content.addStretch()
        self.kind.currentIndexChanged.connect(self._formats)
        self.format.currentIndexChanged.connect(self.update_controls)
        self.selection.currentIndexChanged.connect(self._select)
        self._formats()
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.refresh_sources()

    def refresh_sources(self, selected=None):
        if self.busy:
            return
        selected = selected or self.selection.currentData()
        self.selection.blockSignals(True)
        self.selection.clear()
        self.selection.addItem("Select completed run", None)
        try:
            self.runs = (
                [r for r in AnalyticsStore(self.project).list_runs() if r.status == "completed"]
                if self.project
                else []
            )
            for r in self.runs:
                self.selection.addItem(f"{r.name} v{r.version_no} · {r.run_id[:8]}", r.run_id)
            self.selection.setCurrentIndex(
                max(0, self.selection.findData(selected)) or (1 if self.runs else 0)
            )
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))
        finally:
            self.selection.blockSignals(False)
        self._select()

    def _formats(self, *_):
        self.format.clear()
        self.format.addItems(
            ["HTML", "PDF"] if self.kind.currentIndex() == 2 else ["CSV", "XLSX", "Parquet"]
        )
        self.update_controls()

    def _select(self, *_):
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        self.summary.setText(
            f"{run.accepted} accepted · {run.excluded} excluded · {run.flagged} flagged rows"
            if run
            else "Complete a pipeline run to export its results."
        )
        self.comparison.clear()
        self.comparison.addItem("No comparison", None)
        self.dashboard.clear()
        self.dashboard.addItem("No dashboard", None)
        if run:
            for other in self.runs:
                if other.run_id != run.run_id:
                    self.comparison.addItem(
                        f"{other.name} v{other.version_no} - {other.run_id[:8]}", other.run_id
                    )
            for saved in DashboardStore(self.project).list():
                if saved.target_type == "run" and saved.target_id == run.run_id:
                    self.dashboard.addItem(saved.name, saved)
        self.update_controls()

    def _export(self):
        if not self.export.isEnabled():
            return
        extension = self.format.currentText().lower()
        kind = ("clean", "review", "quality")[self.kind.currentIndex()]
        run_id = self.selection.currentData()
        default = self.project.workspace / f"{kind}_{run_id[:8]}.{extension}"
        target, _ = QFileDialog.getSaveFileName(
            self, "Save export", str(default), f"{extension.upper()} (*.{extension})"
        )
        if not target:
            return
        if not Path(target).suffix:
            target += f".{extension}"
        if Path(target).suffix.lower() != f".{extension}":
            self.notice.setText("Choose the selected file extension.")
            return
        self.export_to(target, kind, overwrite=Path(target).exists())

    def export_to(self, target, kind, *, overwrite=False):
        project = self.project
        run_id = self.selection.currentData()
        if not project or not run_id:
            return

        comparison, dashboard = self.comparison.currentData(), self.dashboard.currentData()

        def work():
            store = AnalyticsStore(project)
            if kind == "quality":
                return (
                    "quality",
                    prepare_quality_report(
                        store,
                        run_id,
                        target,
                        overwrite=overwrite,
                        comparison_run_id=comparison,
                        dashboard=dashboard,
                    ),
                )
            return ("run", export_run(store, run_id, target, kind=kind, overwrite=overwrite))

        def ready(payload):
            tag, data = payload
            path = finalize_quality_report(data) if tag == "quality" else data
            self.notice.setText(f"Export saved: {path}")

        self.run_task(
            work,
            ready,
            "Exporting selected run…",
        )

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for w in (self.selection, self.kind, self.format):
            w.setEnabled(enabled)
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        error = ""
        if run and self.kind.currentIndex() == 0 and self.format.currentText() == "Parquet":
            try:
                validate_parquet_headers(run.columns)
            except ProjectError as exc:
                error = str(exc)
        self.format_notice.setText(error)
        self.format_notice.setVisible(bool(error))
        self.export.setEnabled(enabled and run is not None and not error)
        self.comparison.setEnabled(enabled and run is not None and self.kind.currentIndex() == 2)
        self.dashboard.setEnabled(enabled and run is not None and self.kind.currentIndex() == 2)
