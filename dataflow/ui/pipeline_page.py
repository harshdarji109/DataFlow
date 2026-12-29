"""Versioned no-code ordered pipeline editor and run entry point."""

from dataclasses import replace
from itertools import pairwise

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from dataflow.engine.dataset import Dataset
from dataflow.engine.demo import attendance_steps, sales_steps
from dataflow.engine.pipeline import run_pipeline, validate_pipeline
from dataflow.engine.readers import ReaderError, fingerprint, preview_dataset
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.graph_editor import GraphEditor
from dataflow.ui.pages import PAGES, action, card, fields, label, make_button
from dataflow.ui.step_dialog import StepDialog


class PipelinePage(DataPage):
    def __init__(self, navigate, run_version):
        super().__init__(PAGES["pipelines"])
        self.run_version = run_version
        self.versions = []
        self.sources = []
        self.steps = []
        self.version = None
        self.loading = False
        self.dirty = False
        self.graph_mode = False
        self.positions = {}
        settings = card()
        layout = QVBoxLayout(settings)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        settings_header = QHBoxLayout()
        settings_header.addWidget(label("Pipeline setup", "sectionHeading"), 1)
        self.new = make_button("New pipeline", "newPipeline", self._new)
        settings_header.addWidget(self.new)
        layout.addLayout(settings_header)
        self.saved = QComboBox()
        self.saved.setObjectName("savedPipelines")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Pipeline name")
        self.name.setObjectName("pipelineName")
        self.source = QComboBox()
        self.source.setObjectName("pipelineSource")
        layout.addLayout(fields(
            ("Saved version", self.saved), ("Name", self.name), ("Saved source", self.source)
        ))
        self.follow_source = QCheckBox("Use the latest saved source on each run")
        self.follow_source.setObjectName("followSavedSource")
        self.follow_source.setToolTip(
            "Applies to manual and scheduled runs. Save updated input in Import data before running."
        )
        layout.addWidget(self.follow_source)
        footer = QHBoxLayout()
        self.template = QComboBox()
        self.template.setAccessibleName("Example pipeline")
        self.template.addItems(["Sales example", "Attendance example"])
        self.load_template = make_button("Load example", "loadTemplate", self._template)
        footer.addWidget(self.notice, 1)
        for widget in (self.template, self.load_template):
            footer.addWidget(widget)
        layout.addLayout(footer)
        self.content.addWidget(settings)
        body = card()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(20, 20, 20, 20)
        graph_row = QHBoxLayout()
        graph_row.addWidget(label("Processing steps", "sectionHeading"), 1)
        self.graph_button = make_button("Open graph", "openGraph", self._graph)
        self.linear_button = make_button("Use list order", "linearOrder", self._linear)
        graph_row.addWidget(self.graph_button)
        graph_row.addWidget(self.linear_button)
        bl.addLayout(graph_row)
        self.buttons = []
        row = QHBoxLayout()
        for text, name, callback in [
            ("Add step", "addStep", self._add),
            ("Edit", "editStep", self._edit),
            ("Enable / disable", "toggleStep", self._toggle),
            ("Move up", "moveUp", lambda: self._move(-1)),
            ("Move down", "moveDown", lambda: self._move(1)),
            ("Remove step", "removeStep", self._remove),
        ]:
            button = make_button(text, name, callback)
            row.addWidget(button)
            self.buttons.append(button)
        row.addStretch()
        bl.addLayout(row)
        self.table = data_table("pipelineSteps", 220)
        bl.addWidget(self.table)
        self.schema = label("", "cardText", True)
        bl.addWidget(self.schema)
        row = QHBoxLayout()
        self.save = make_button("Save new version", "savePipeline", self._save, primary=True)
        self.run = make_button("Run saved version", "runPipeline", self._run)
        self.preview = make_button("Preview sample", "previewPipeline", self._preview)
        row.addWidget(self.preview)
        row.addStretch()
        row.addWidget(self.run)
        row.addWidget(self.save)
        bl.addLayout(row)
        self.content.addWidget(body)
        comparison = card()
        comparison_layout = QVBoxLayout(comparison)
        comparison_layout.setContentsMargins(20, 20, 20, 20)
        comparison_layout.addWidget(label("Sample before / after", "sectionHeading"))
        self.preview_notice = label(
            "Preview up to 100 input rows. Sample statistics are not full-run results.",
            "cardText",
            True,
        )
        comparison_layout.addWidget(self.preview_notice)
        comparisons = QHBoxLayout()
        self.before = data_table("pipelineBefore", 180)
        self.after = data_table("pipelineAfter", 180)
        for title, table in (("Before", self.before), ("After", self.after)):
            pane = QVBoxLayout()
            pane.addWidget(label(title, "cardHeading"))
            pane.addWidget(table)
            comparisons.addLayout(pane, 1)
        comparison_layout.addLayout(comparisons)
        self.content.addWidget(comparison)
        self.content.addWidget(action("Import data", "pipelineImport", "import", navigate))
        self.content.addStretch()
        self.saved.currentIndexChanged.connect(self._load_version)
        self.source.currentIndexChanged.connect(self._changed)
        self.name.textChanged.connect(self._changed)
        self.follow_source.toggled.connect(self._changed)
        self.table.itemSelectionChanged.connect(self.update_controls)

        tab_chain = (
            self.saved,
            self.name,
            self.source,
            self.follow_source,
            self.new,
            self.template,
            self.load_template,
            self.graph_button,
            self.linear_button,
            self.table,
            self.preview,
            self.run,
            self.save,
        )
        for first, second in pairwise(tab_chain):
            self.setTabOrder(first, second)

        save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_shortcut.activated.connect(self._shortcut_save)
        run_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        run_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        run_shortcut.activated.connect(self._shortcut_run)

        self.set_project(None)

    def _shortcut_save(self):
        if self.save.isEnabled():
            self._save()

    def _shortcut_run(self):
        if self.run.isEnabled():
            self._run()

    def _confirm_discard(self):
        if self.loading or not self.dirty or not self.steps:
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved pipeline changes",
            "Discard unsaved pipeline changes?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.version = None
        self.steps = []
        self.graph_mode = False
        self.positions = {}
        self.dirty = False
        self.loading = True
        self.name.clear()
        self.follow_source.setChecked(False)
        self.loading = False
        self.refresh_sources()
        self._render()

    def refresh_sources(self):
        old_source = self.source.currentData()
        old_version = self.version.version_id if self.version else None
        self.loading = True
        try:
            self.sources = SourceStore(self.project).list_sources() if self.project else []
            self.versions = PipelineStore(self.project).list_versions() if self.project else []
            self.source.clear()
            self.source.addItem("Select saved source", None)
            for s in self.sources:
                self.source.addItem(s.title, s.source_id)
            self.source.setCurrentIndex(
                max(0, self.source.findData(old_source)) or (1 if self.sources else 0)
            )
            self.saved.clear()
            self.saved.addItem("New unsaved pipeline", None)
            for v in self.versions:
                self.saved.addItem(f"{v.name} · v{v.version_no}", v.version_id)
            self.saved.setCurrentIndex(max(0, self.saved.findData(old_version)))
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._validate()
        self.update_controls()

    def _reset(self, *, dirty=True):
        self.loading = True
        self.version = None
        self.steps = []
        self.graph_mode = False
        self.positions = {}
        self.name.clear()
        self.follow_source.setChecked(False)
        self.saved.setCurrentIndex(0)
        self.loading = False
        self.dirty = dirty
        self._render()

    def _new(self):
        if not self._confirm_discard():
            return
        self._reset(dirty=True)

    def load_quality_draft(self, source_id, steps):
        self._reset(dirty=False)
        self.loading = True
        self.source.setCurrentIndex(self.source.findData(source_id))
        self.name.setText("Quality assistant draft")
        self.steps = list(steps)
        self.loading = False
        self.dirty = True
        self._render()

    def _load_version(self):
        if self.loading:
            return
        if not self._confirm_discard():
            self.saved.blockSignals(True)
            self.saved.setCurrentIndex(
                max(0, self.saved.findData(self.version.version_id if self.version else None))
            )
            self.saved.blockSignals(False)
            return
        v = next((v for v in self.versions if v.version_id == self.saved.currentData()), None)
        if v is None:
            self._reset(dirty=True)
            return
        self.loading = True
        self.version = v
        self.steps = list(v.steps)
        self.graph_mode = True
        self.positions = dict(v.positions)
        self.name.setText(v.name)
        self.follow_source.setChecked(v.source_revision is None)
        self.source.setCurrentIndex(max(0, self.source.findData(v.source_id)))
        self.loading = False
        self.dirty = False
        self._render()

    def _source(self):
        registered = next(
            (s for s in self.sources if s.source_id == self.source.currentData()), None
        )
        return self.version.input_source(registered) if self.version and not self.dirty else registered

    def _ordered(self):
        if self.graph_mode:
            return list(self.steps)
        return [
            replace(s, depends_on=(self.steps[i - 1].step_id,) if i else ())
            for i, s in enumerate(self.steps)
        ]

    def _columns(self, index):
        source = self._source()
        if source is None:
            raise ValueError("Select a saved source.")
        return validate_pipeline(Dataset.from_rows(source.columns, []), self._ordered()[:index])[1]

    def _template(self):
        if not self._confirm_discard():
            return
        self.graph_mode = False
        self.positions = {}
        self.steps = sales_steps() if self.template.currentIndex() == 0 else attendance_steps()
        if not self.name.text().strip():
            self.name.setText(self.template.currentText())
        self.dirty = True
        self._render()

    def _dialog(self, index, step=None):
        try:
            columns = self._columns(index)
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        dialog = StepDialog(columns, step, self)
        try:
            if dialog.exec() and dialog.result_step:
                if step is None:
                    deps = (self.steps[-1].step_id,) if self.graph_mode and self.steps else ()
                    self.steps.append(replace(dialog.result_step, depends_on=deps))
                else:
                    self.steps[index] = replace(dialog.result_step, depends_on=step.depends_on)
                self.dirty = True
                self._render(index)
        finally:
            dialog.deleteLater()

    def _add(self):
        self._dialog(len(self.steps))

    def _row(self):
        return self.table.currentRow()

    def _edit(self):
        i = self._row()
        if 0 <= i < len(self.steps):
            self._dialog(i, self.steps[i])

    def _toggle(self):
        i = self._row()
        if 0 <= i < len(self.steps):
            self.steps[i] = replace(self.steps[i], enabled=not self.steps[i].enabled)
            self.dirty = True
            self._render(i)

    def _move(self, direction):
        i = self._row()
        j = i + direction
        if 0 <= i < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self.dirty = True
            self._render(j)

    def _remove(self):
        i = self._row()
        if 0 <= i < len(self.steps):
            removed = self.steps.pop(i)
            self.steps = [
                replace(s, depends_on=tuple(d for d in s.depends_on if d != removed.step_id))
                for s in self.steps
            ]
            self.positions.pop(removed.step_id, None)
            self.dirty = True
            self._render(max(0, i - 1))

    def _changed(self, *_):
        if not self.loading:
            self.dirty = True
            self._clear_preview()
            self._validate()
            self.update_controls()

    def _graph(self):
        source = self._source()
        if not source:
            return
        dialog = GraphEditor(source.columns, self._ordered(), self.positions, self)
        try:
            if dialog.exec():
                self.steps = dialog.steps
                self.positions = dialog.positions
                self.graph_mode = True
                self.dirty = True
                self._render()
        finally:
            dialog.deleteLater()

    def _linear(self):
        self.graph_mode = False
        self.positions = {}
        self.dirty = True
        self._render()

    def _render(self, index=0):
        self._clear_preview()
        fill_table(
            self.table,
            ("Step", "Rule", "Enabled", "Settings"),
            [
                (
                    i + 1,
                    s.operation,
                    "Yes" if s.enabled else "No",
                    ", ".join(f"{k}: {v}" for k, v in s.params.items()),
                )
                for i, s in enumerate(self.steps)
            ],
        )
        if self.steps:
            self.table.selectRow(min(index, len(self.steps) - 1))
        self._validate()
        self.update_controls()

    def _validate(self):
        try:
            cols = self._columns(len(self.steps))
            self.schema.setText("Output columns: " + ", ".join(cols))
            self.valid = bool(self.steps and any(s.enabled for s in self.steps))
            if not self.steps:
                self.notice.setText("Add a processing step.")
            elif not self.valid:
                self.notice.setText("Enable a processing step.")
            elif not self.name.text().strip():
                self.notice.setText("Enter a pipeline name.")
            else:
                self.notice.setText("Unsaved changes" if self.dirty else "Pipeline ready")
        except ValueError as exc:
            self.valid = False
            self.schema.setText("")
            self.notice.setText(str(exc))

    def _save(self):
        try:
            self.version = PipelineStore(self.project).save(
                self.name.text(),
                self.source.currentData(),
                self._ordered(),
                pipeline_id=self.version.pipeline_id if self.version else None,
                positions=self.positions,
                follow_source=self.follow_source.isChecked(),
            )
            self.dirty = False
            self.refresh_sources()
            self.notice.setText(f"Saved version {self.version.version_no}.")
            self.update_controls()
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))

    def _run(self):
        if self.version and not self.dirty:
            self.run_version(self.version.version_id)

    def _clear_preview(self):
        fill_table(self.before, (), ())
        fill_table(self.after, (), ())
        self.preview_notice.setText(
            "Preview up to 100 input rows. Sample statistics are not full-run results."
        )

    def _preview(self):
        source = self._source()
        steps = self._ordered()
        if not source:
            return

        def work():
            if fingerprint(source.path) != source.fingerprint:
                raise ReaderError(
                    "Source changed. Restore the expected file, or save the updated source "
                    "and create a new pipeline version."
                )
            sample = preview_dataset(source.path, source.options)
            if fingerprint(source.path) != source.fingerprint or sample.columns != source.columns:
                raise ReaderError("Source changed during preview.")
            return sample, run_pipeline(Dataset.from_rows(sample.columns, sample.rows), steps)

        def ready(value):
            sample, result = value
            fill_table(self.before, sample.columns, sample.rows)
            fill_table(self.after, result.clean.columns, [r.values for r in result.clean.rows])
            self.preview_notice.setText(
                f"Sample only: {result.input_count} input, {result.accepted_count} accepted, {result.excluded_count} excluded; no run saved."
            )
            self.notice.setText("Preview complete. Save a version to run all rows.")

        self.run_task(work, ready, "Processing sample…")

    def update_controls(self):
        enabled = bool(self.project and not self.busy)
        available = enabled and self._source() is not None
        for widget in (self.saved, self.name, self.source, self.follow_source, self.new, self.template):
            widget.setEnabled(enabled)
        self.load_template.setEnabled(available)
        self.buttons[0].setEnabled(available)
        i = self._row()
        selected = available and 0 <= i < len(self.steps)
        for b in self.buttons[1:]:
            b.setEnabled(selected)
        self.buttons[3].setEnabled(selected and i > 0 and not self.graph_mode)
        self.buttons[4].setEnabled(selected and i < len(self.steps) - 1 and not self.graph_mode)
        self.graph_button.setEnabled(available)
        self.linear_button.setEnabled(available and self.graph_mode)
        self.save.setEnabled(
            available
            and getattr(self, "valid", False)
            and bool(self.name.text().strip())
            and self.dirty
        )
        self.run.setEnabled(enabled and self.version is not None and not self.dirty)
        self.preview.setEnabled(available and getattr(self, "valid", False))
