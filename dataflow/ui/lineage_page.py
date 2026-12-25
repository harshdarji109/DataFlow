"""Visual run lineage with source row tracing and field-change audit."""

import json
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.lineage import trace_export, trace_run
from dataflow.storage.analytics import AnalyticsStore, _table
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class LineageGraph(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setMinimumHeight(280)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor("#f5f7fa"))
        self.setObjectName("lineageGraph")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.scene().items():
            self.fitInView(self.scene().sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def draw(self, trace):
        scene = self.scene()
        scene.clear()
        if not trace:
            return
        width, height, gap = 190, 180, 36
        descriptions = [
            (
                "Source origins",
                "\n".join(f"{Path(o.path).name} · row {o.row}" for o in trace.origins[:5])
                + (f"\n+{len(trace.origins) - 5} more" if len(trace.origins) > 5 else ""),
            ),
            (
                "Pipeline version",
                str(trace.version.get("name", "Pipeline"))
                + f" v{trace.version.get('version_no', '')}\n"
                + "\n".join(str(s[0]) for s in trace.steps[:5])
                + ("\n…" if len(trace.steps) > 5 else ""),
            ),
            (
                "Completed run",
                f"{trace.run_id[:12]}\nSource row {trace.row}\n{trace.status.title()}\n{len(trace.changes)} field changes",
            ),
            (
                "Downstream",
                "Dashboard · Reports\n"
                + "\n".join(f"{e[0]}: {Path(e[1]).name}" for e in trace.exports[:3])
                + (f"\n+{len(trace.exports) - 3} more" if len(trace.exports) > 3 else ""),
            ),
        ]
        for index, (title, detail) in enumerate(descriptions):
            x = 12 + index * (width + gap)
            scene.addRect(
                QRectF(x, 12, width, height), QPen(QColor("#a5b3c2")), QBrush(QColor("#ffffff"))
            )
            heading = scene.addText(title)
            heading.setDefaultTextColor(QColor("#006c5e"))
            heading.setPos(x + 8, 22)
            heading.setTextWidth(width - 16)
            text = scene.addText(detail or "—")
            text.setDefaultTextColor(QColor("#18283a"))
            text.setTextWidth(width - 16)
            text.setPos(x + 8, 52)
            if index < len(descriptions) - 1:
                pen = QPen(QColor("#007362"), 2)
                start, end, y = x + width, x + width + gap, 100
                scene.addLine(start, y, end, y, pen)
                scene.addLine(end - 7, y - 5, end, y, pen)
                scene.addLine(end - 7, y + 5, end, y, pen)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-10, -10, 10, 10))
        self.fitInView(scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)


class LineagePage(DataPage):
    def __init__(self):
        super().__init__(PAGES["lineage"])
        self.runs = []
        self.trace = None
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        self.run = QComboBox()
        self.run.setObjectName("lineageRun")
        self.row = QSpinBox()
        self.row.setRange(1, 2147483647)
        self.row.setObjectName("lineageRow")
        layout.addLayout(fields(("Completed run", self.run), ("Source data row", self.row)))
        self.column = QComboBox()
        self.search_value = QLineEdit()
        self.search_value.setPlaceholderText("Exact accepted value or original reviewed value")
        layout.addLayout(fields(("Search column", self.column), ("Value", self.search_value)))
        row = QHBoxLayout()
        self.search = make_button("Find row", "lineageFind", self._find)
        self.trace_button = make_button("Trace row", "lineageTrace", self._trace, primary=True)
        self.export = make_button("Export audit…", "lineageExport", self._export)
        for button in (self.search, self.trace_button, self.export):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("Lineage graph", "sectionHeading"))
        self.graph = LineageGraph()
        layout.addWidget(self.graph)
        self.summary = label("Select a completed run and trace a row.", "cardText", True)
        layout.addWidget(self.summary)
        self.content.addWidget(panel)
        for title, attr, name, height in (
            ("Source row origins", "origins", "lineageOrigins", 135),
            ("Processing step history", "steps", "lineageSteps", 170),
            ("Field changes", "changes", "lineageChanges", 180),
            ("Final values", "values", "lineageValues", 145),
            ("Review events", "review", "lineageReview", 145),
            ("Recorded exports", "exports", "lineageExports", 120),
        ):
            panel = card()
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(16, 16, 16, 16)
            layout.addWidget(label(title, "sectionHeading"))
            table = data_table(name, height)
            setattr(self, attr, table)
            layout.addWidget(table)
            self.content.addWidget(panel)
        self.content.addStretch()
        self.run.currentIndexChanged.connect(self._select)
        self.row.valueChanged.connect(self._clear)
        self.search_value.textChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.refresh_sources()

    def refresh_sources(self):
        previous = self.run.currentData()
        self.run.blockSignals(True)
        self.run.clear()
        self.run.addItem("Select completed run", None)
        try:
            self.runs = (
                AnalyticsStore(self.project).list_runs(status="completed") if self.project else []
            )
            for run in self.runs:
                self.run.addItem(f"{run.name} v{run.version_no} · {run.started_at}", run.run_id)
            self.run.setCurrentIndex(max(0, self.run.findData(previous)) or (1 if self.runs else 0))
        except Exception as exc:  # noqa: BLE001
            self.notice.setText(str(exc))
        self.run.blockSignals(False)
        self._select()

    def _select(self):
        run = next((r for r in self.runs if r.run_id == self.run.currentData()), None)
        self.column.clear()
        if run:
            self.column.addItems(run.columns)
            self.row.setMaximum(max(1, run.input_count or 1))
        self._clear()

    def _clear(self, *_):
        self.trace = None
        self.graph.draw(None)
        for table in (self.origins, self.steps, self.changes, self.values, self.review, self.exports):
            fill_table(table, (), ())
        self.summary.setText("Select a source row to view provenance and processing history.")
        self.update_controls()

    def _find(self):
        project, run_id, value, column = (
            self.project,
            self.run.currentData(),
            self.search_value.text(),
            self.column.currentText(),
        )

        def work():
            store = AnalyticsStore(project)
            run = store.get(run_id)
            index = run.columns.index(column)
            with store.connect() as db:
                rows = db.execute(
                    f"SELECT source_row FROM {_table(run_id)} WHERE CAST(c{index} AS VARCHAR)=? ORDER BY source_row",
                    [value],
                ).fetchall()
            matches = {r[0] for r in rows}
            matches.update(
                r[0] for r in store.review(run_id) if str(json.loads(r[7]).get(column, "")) == value
            )
            return sorted(matches)

        def ready(matches):
            if matches:
                self.row.setValue(matches[0])
                self.notice.setText(
                    f"{len(matches)} matching rows. Source row {matches[0]} selected; choose Trace row."
                )
            else:
                self.notice.setText("No matching source row found.")

        self.run_task(work, ready, "Searching run…")

    def _trace(self):
        project, run_id, row = self.project, self.run.currentData(), self.row.value()
        self.run_task(lambda: trace_run(project, run_id, row), self._ready, "Tracing source row…")

    def _ready(self, trace):
        self.trace = trace
        self.graph.draw(trace)
        self.summary.setText(
            f"Source row {trace.row} · {trace.status.title()} · {len(trace.origins)} origin links · "
            + (
                f"{len(trace.changes)} field-change events"
                if trace.detailed
                else "Detailed field history available for new runs; historical review records shown."
            )
        )
        fill_table(
            self.origins,
            ("File / table", "Sheet / table", "Row", "Relation", "Fingerprint"),
            [(o.path, o.section, o.row, o.relation, o.fingerprint) for o in trace.origins],
        )
        fill_table(
            self.changes,
            ("Step", "Change", "Column", "Input columns", "Before", "After"),
            trace.changes,
        )
        fill_table(self.steps, ("Step", "Operation", "Status", "In", "Out", "Excluded", "Flagged"), [step[:7] for step in trace.steps])
        fill_table(self.values, ("Column", "Final value"), list((trace.clean or {}).items()))
        fill_table(
            self.review,
            ("Row", "Step", "Reason code", "Reason", "Excluded"),
            [r[:5] for r in trace.review],
        )
        fill_table(self.exports, ("Kind", "Destination", "Time"), trace.exports)
        self.notice.setText("Row trace ready.")
        self.update_controls()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export audit trail",
            "row-lineage.csv",
            "CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)",
        )
        if path and self.trace:
            if not Path(path).suffix:
                path += ".csv"
            trace = self.trace
            self.run_task(
                lambda: trace_export(self.project, trace, path, overwrite=Path(path).exists()),
                lambda result: self.notice.setText(f"Audit exported: {result}"),
                "Exporting lineage…",
            )

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy and self.run.currentData())
        for widget in (self.row, self.column, self.search_value, self.trace_button):
            widget.setEnabled(enabled)
        self.run.setEnabled(bool(self.project and not self.busy))
        self.search.setEnabled(
            enabled and bool(self.column.currentText()) and bool(self.search_value.text())
        )
        self.export.setEnabled(enabled and self.trace is not None)
