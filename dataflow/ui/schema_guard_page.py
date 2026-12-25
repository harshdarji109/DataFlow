"""Review source revisions and validate proposed pipeline adaptations."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.schema_guard import inspect_schema, save_candidate, save_mapped_version
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class SchemaGuardPage(DataPage):
    def __init__(self):
        super().__init__(PAGES["schema_guard"])
        self.sources, self.report, self.saved_candidate = [], None, None
        self.loading = False
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        self.source = QComboBox()
        self.source.setObjectName("schemaSource")
        layout.addLayout(fields(("Saved source", self.source)))
        self.path = QLineEdit()
        self.path.setObjectName("schemaCandidatePath")
        row = QHBoxLayout()
        row.addWidget(self.path, 1)
        self.browse = make_button("Browse…", "schemaBrowse", self._browse)
        row.addWidget(self.browse)
        layout.addWidget(label("Candidate file", "cardText"))
        layout.addLayout(row)
        self.sheet = QLineEdit()
        self.header = QSpinBox()
        self.header.setRange(0, 100000)
        self.header.setValue(1)
        layout.addLayout(
            fields(("Worksheet / SQLite table", self.sheet), ("Header row", self.header))
        )
        row = QHBoxLayout()
        self.check = make_button("Check schema", "schemaCheck", self._check, primary=True)
        self.save_source = make_button("Save candidate source", "schemaSaveCandidate", self._save)
        row.addWidget(self.check)
        row.addWidget(self.save_source)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        changes = card()
        layout = QVBoxLayout(changes)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("Schema differences", "sectionHeading"))
        self.changes = data_table("schemaChanges", 170)
        layout.addWidget(self.changes)
        layout.addWidget(
            label(
                "Possible renames are suggestions. Confirm each new=old mapping before saving a revised pipeline.",
                "cardText",
                True,
            )
        )
        self.mapping = QPlainTextEdit()
        self.mapping.setObjectName("schemaMapping")
        self.mapping.setMaximumHeight(100)
        layout.addWidget(self.mapping)
        self.content.addWidget(changes)
        impacts = card()
        layout = QVBoxLayout(impacts)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("Pipeline and schedule impact", "sectionHeading"))
        self.impacts = data_table("schemaImpacts", 180)
        layout.addWidget(self.impacts)
        self.version = QComboBox()
        self.version.setObjectName("schemaVersion")
        layout.addLayout(fields(("Pipeline to adapt", self.version)))
        self.save_version = make_button(
            "Validate mapping and save new version", "schemaSaveVersion", self._save_version
        )
        layout.addWidget(self.save_version)
        self.content.addWidget(impacts)
        self.content.addStretch()
        self.source.currentIndexChanged.connect(self._select)
        self.path.textChanged.connect(self._invalidate)
        self.sheet.textChanged.connect(self._invalidate)
        self.header.valueChanged.connect(self._invalidate)
        self.version.currentIndexChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.refresh_sources()

    def refresh_sources(self):
        old = self.source.currentData()
        self.loading = True
        self.source.clear()
        self.source.addItem("Select saved source", None)
        try:
            self.sources = SourceStore(self.project).list_sources() if self.project else []
            for source in self.sources:
                self.source.addItem(source.title, source.source_id)
            self.source.setCurrentIndex(
                max(0, self.source.findData(old)) or (1 if self.sources else 0)
            )
        except Exception as exc:  # noqa: BLE001 - desktop boundary
            self.notice.setText(str(exc))
        self.loading = False
        self._select()

    def _source(self):
        return next((s for s in self.sources if s.source_id == self.source.currentData()), None)

    def _select(self):
        if self.loading:
            return
        source = self._source()
        self.loading = True
        self.path.setText(str(source.path) if source else "")
        self.sheet.setText((source.options.sheet or source.options.table or "") if source else "")
        self.header.setValue(source.options.header_row if source else 1)
        self.loading = False
        self._invalidate()
        self.notice.setText(
            "Choose a candidate file or check the current source."
            if source
            else "Open a project and save a source first."
        )

    def _invalidate(self, *_):
        if self.loading:
            return
        self.report = self.saved_candidate = None
        fill_table(self.changes, (), ())
        fill_table(self.impacts, (), ())
        self.mapping.clear()
        self.version.clear()
        self.update_controls()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose candidate",
            self.path.text(),
            "Data (*.csv *.xlsx *.json *.parquet *.sqlite *.db *.sqlite3)",
        )
        if path:
            self.path.setText(path)

    def _check(self):
        source, project, path = self._source(), self.project, Path(self.path.text().strip())
        if not source:
            return
        suffix = path.suffix.lower()
        options = replace(
            source.options,
            header_row=self.header.value(),
            sheet=(self.sheet.text().strip() or None) if suffix == ".xlsx" else None,
            table=(self.sheet.text().strip() or None)
            if suffix in (".sqlite", ".db", ".sqlite3")
            else None,
        )
        self._invalidate()

        def ready(report):
            self.report = report
            fill_table(
                self.changes,
                ("Change", "Column", "Severity", "Detail"),
                [(c.kind, c.column, c.severity, c.detail) for c in report.changes],
            )
            fill_table(
                self.impacts,
                ("Version", "Binding", "Candidate", "Schedules", "Detail"),
                [
                    (i.name, i.binding, i.compatibility, i.schedules, i.detail)
                    for i in report.impacts
                ],
            )
            self.mapping.setPlainText(
                "\n".join(f"{new}={old}" for new, old in report.suggestions.items())
            )
            self.version.clear()
            for impact in report.impacts:
                if not impact.name.endswith(" (workflow)"):
                    self.version.addItem(impact.name, impact.version_id)
            self.notice.setText(
                f"Checked {report.profile.row_count:,} rows. {len(report.changes)} differences; {sum(i.compatibility == 'Breaking' for i in report.impacts)} incompatible versions."
            )

        self.run_task(
            lambda: inspect_schema(project, source, path, options),
            ready,
            "Comparing source schema…",
        )

    def _save(self):
        project, report = self.project, self.report
        if not report:
            return

        def ready(source):
            self.saved_candidate = source
            self.sources = [source if s.source_id == source.source_id else s for s in self.sources]
            self.notice.setText(
                "Candidate registered. Existing pinned pipeline versions keep their saved input settings."
            )

        self.run_task(lambda: save_candidate(project, report), ready, "Saving candidate revision…")

    def _save_version(self):
        mapping = {}
        try:
            for line in self.mapping.toPlainText().splitlines():
                if not line.strip():
                    continue
                new, sep, old = line.partition("=")
                if not sep or not new.strip() or not old.strip() or new.strip() in mapping:
                    raise ValueError("Use unique new=old mappings, one per line.")
                mapping[new.strip()] = old.strip()
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        project, source, version = self.project, self.saved_candidate, self.version.currentData()
        self.run_task(
            lambda: save_mapped_version(project, version, source, mapping),
            lambda v: self.notice.setText(
                f"Saved {v.name} v{v.version_no}. Original version retained."
            ),
            "Validating mapped pipeline…",
        )

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for widget in (
            self.source,
            self.path,
            self.sheet,
            self.header,
            self.browse,
            self.mapping,
            self.version,
        ):
            widget.setEnabled(enabled)
        self.check.setEnabled(
            enabled and self._source() is not None and bool(self.path.text().strip())
        )
        self.save_source.setEnabled(
            enabled and self.report is not None and self.saved_candidate is None
        )
        self.save_version.setEnabled(
            enabled and self.saved_candidate is not None and self.version.currentData() is not None
        )
