"""Full dataset quality scan, issue examples and persistent type overrides."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.profiling import DATE_FORMATS, TYPES, profile_dataset
from dataflow.engine.quality_assistant import quality_score, suggestions
from dataflow.engine.readers import ReaderError, fingerprint
from dataflow.storage.schema_history import capture_profile
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, action, card, label, make_button
from dataflow.ui.projects import OPERATION_ERRORS


def scan_source(source, overrides):
    if fingerprint(source.path) != source.fingerprint:
        raise ReaderError("Source file changed. Preview and save it again on Import data.")
    result = profile_dataset(source.path, source.options, overrides)
    if fingerprint(source.path) != source.fingerprint:
        raise ReaderError("Source changed during scan. Preview and save it again.")
    return result


class ProfilePage(DataPage):
    def __init__(self, navigate, open_draft=None):
        super().__init__(PAGES["profile"])
        self.setObjectName("profilePage")
        self.sources = []
        self.report = None
        self.overrides = {}
        self.loading = False
        self.open_draft = open_draft
        top = card()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(20, 20, 20, 20)
        top_layout.addWidget(label("Dataset", "sectionHeading"))
        self.selection = QComboBox()
        self.selection.setObjectName("profileSource")
        self.selection.setMinimumContentsLength(18)
        self.selection.currentIndexChanged.connect(self._select_source)
        top_layout.addWidget(self.selection)
        self.path = label("", "cardText", True)
        top_layout.addWidget(self.path)
        actions = QHBoxLayout()
        self.scan = make_button("Run full scan", "runProfile", self._scan, primary=True)
        self.import_button = action("Import data", "profileImport", "import", navigate)
        self.back = action("Go to projects", "back_profile", "projects", navigate)
        actions.addWidget(self.scan)
        actions.addStretch()
        actions.addWidget(self.import_button)
        actions.addWidget(self.back)
        top_layout.addLayout(actions)
        top_layout.addWidget(self.notice)
        self.content.addWidget(top)

        self.summary = card()
        summary_layout = QHBoxLayout(self.summary)
        summary_layout.setContentsMargins(20, 20, 20, 20)
        self.metrics = []
        for title in ("Rows scanned", "Columns", "Duplicate rows", "Missing cells"):
            metric = QVBoxLayout()
            metric.addWidget(label(title, "cardText", True))
            value = label("—", "projectHeading")
            metric.addWidget(value)
            self.metrics.append(value)
            summary_layout.addLayout(metric, 1)
        self.content.addWidget(self.summary)
        quality = card()
        quality_layout = QVBoxLayout(quality)
        quality_layout.setContentsMargins(20, 20, 20, 20)
        quality_layout.addWidget(label("Data Quality assistant", "sectionHeading"))
        self.score = label("Run a full scan to calculate quality.", "projectHeading", True)
        quality_layout.addWidget(self.score)
        self.score_details = label("", "cardText", True)
        quality_layout.addWidget(self.score_details)
        weight_row = QHBoxLayout()
        self.weights = []
        for name in ("Completeness", "Type validity", "Uniqueness"):
            control = QSpinBox()
            control.setRange(0, 100)
            control.setValue(1)
            control.setAccessibleName(f"{name} weight")
            control.valueChanged.connect(self._show_score)
            weight_row.addWidget(label(name, "cardText"))
            weight_row.addWidget(control)
            self.weights.append(control)
        quality_layout.addLayout(weight_row)
        self.assistant = make_button("Review suggested rules", "qualitySuggestions", self._suggest)
        quality_layout.addWidget(self.assistant)
        self.content.addWidget(quality)
        columns_card = card()
        columns_layout = QVBoxLayout(columns_card)
        columns_layout.setContentsMargins(20, 20, 20, 20)
        columns_layout.addWidget(label("Column quality", "sectionHeading"))
        columns_layout.addWidget(label(
            "Select a column to see examples and adjust its expected type.", "cardText", True
        ))
        self.columns = data_table("columnProfileTable", 190)
        self.columns.horizontalHeader().setDefaultSectionSize(105)
        self.columns.itemSelectionChanged.connect(self._column_selected)
        columns_layout.addWidget(self.columns)

        details = card()
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(20, 20, 20, 20)
        self.column_title = label("Column details", "sectionHeading", True)
        details_layout.addWidget(self.column_title)
        type_row = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.setObjectName("typeOverride")
        self.kind.addItems(("Auto (suggested)", *TYPES))
        self.kind.currentIndexChanged.connect(self.update_controls)
        self.date_format = QComboBox()
        self.date_format.setObjectName("dateFormat")
        self.date_format.addItem("Auto / unambiguous", "")
        formats = ("YYYY-MM-DD", "DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "YYYY/MM/DD")
        for display, value in zip(formats, DATE_FORMATS, strict=True):
            self.date_format.addItem(display, value)
        self.save_type = make_button("Save type and rescan", "saveType", self._save_type)
        type_row.addWidget(self.kind, 1)
        type_row.addWidget(self.date_format, 1)
        details_layout.addLayout(type_row)
        details_layout.addWidget(self.save_type)
        self.examples = data_table("issueExamples", 170)
        details_layout.addWidget(self.examples)
        inspection = QHBoxLayout()
        inspection.setSpacing(16)
        inspection.addWidget(columns_card, 3)
        inspection.addWidget(details, 2)
        self.content.addLayout(inspection)
        duplicates = card()
        dup_layout = QVBoxLayout(duplicates)
        dup_layout.setContentsMargins(20, 20, 20, 20)
        dup_layout.addWidget(label("Exact duplicate examples", "sectionHeading"))
        self.duplicates = data_table("duplicateExamples", 145)
        dup_layout.addWidget(self.duplicates)
        self.content.addWidget(duplicates)
        self.content.addStretch()
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.generation += 1
        self.project = project
        self.report = None
        self.refresh_sources()

    def refresh_sources(self):
        old = self.selection.currentData()
        self.loading = True
        self.selection.clear()
        self.selection.addItem("Select a saved source", None)
        try:
            self.sources = SourceStore(self.project).list_sources() if self.project else []
            for source in self.sources:
                self.selection.addItem(source.title, source.source_id)
            index = self.selection.findData(old)
            self.selection.setCurrentIndex(index if index > 0 else (1 if self.sources else 0))
            self.notice.setText("Select a source and run a full scan." if self.sources else
                                "Save a source on Import data first." if self.project else "Open a project to profile data.")
        except (ValueError, *OPERATION_ERRORS) as exc:
            self.sources = []
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._select_source()

    def _source(self):
        return next((s for s in self.sources if s.source_id == self.selection.currentData()), None)

    def _select_source(self):
        if self.loading:
            return
        source = self._source()
        self.path.setText(str(source.path) if source else "No source selected")
        self.overrides = dict(source.overrides) if source else {}
        self.report = None
        self._show_report()
        self.update_controls()

    def _scan(self):
        source = self._source()
        if not source:
            return
        overrides = dict(self.overrides)
        self.report = None
        self._show_report()

        def ready(result):
            self.report = result
            self._show_report()
            self.notice.setText("Full scan complete. These are observed issues, not cleaning decisions.")

        project = self.project

        def work():
            report = scan_source(source, overrides)
            capture_profile(project, source, report)
            return report

        self.run_task(work, ready, "Scanning every data row…")

    def _show_score(self, *_):
        if not self.report:
            self.score.setText("Run a full scan to calculate quality.")
            self.score_details.clear()
            return
        try:
            data = quality_score(self.report, tuple(w.value() for w in self.weights))
        except ValueError as exc:
            self.score_details.setText(str(exc))
            self.score.setText("Choose quality weights")
            return
        score = data["score"]
        self.score.setText(f"Quality score {score:.1f}%" if score is not None else "Quality score N/A")
        self.score_details.setText(" · ".join(f"{c['name']}: {c['passed']:,}/{c['total']:,} passing" for c in data["components"]))

    def _suggest(self):
        source = self._source()
        if not source or not self.report or not self.open_draft:
            return
        rules = suggestions(self.report, self.overrides)
        dialog = QDialog(self)
        dialog.setWindowTitle("Review quality suggestions")
        dialog.resize(720, 480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Select suggested rules to review in a new pipeline draft.", "sectionHeading", True))
        items = QListWidget()
        items.setObjectName("qualitySuggestionList")
        items.setWordWrap(True)
        for candidate in rules:
            item = QListWidgetItem(f"{candidate.title}\n{candidate.explanation}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            items.addItem(item)
        layout.addWidget(items)
        row = QHBoxLayout()
        add = make_button("Open pipeline draft", "applyQualitySuggestions", dialog.accept, primary=True)
        add.setEnabled(False)
        items.itemChanged.connect(lambda _: add.setEnabled(any(items.item(i).checkState() == Qt.CheckState.Checked for i in range(items.count()))))
        row.addWidget(make_button("Cancel", "cancelQualitySuggestions", dialog.reject))
        row.addWidget(add)
        layout.addLayout(row)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                steps = [
                    rule.step()
                    for i, rule in enumerate(rules)
                    if items.item(i).checkState() == Qt.CheckState.Checked
                ]
                if steps:
                    self.open_draft(source.source_id, steps)
        finally:
            dialog.deleteLater()

    def _show_report(self, selected=0):
        report = self.report
        self.columns.blockSignals(True)
        if report:
            values = (report.row_count, report.column_count, report.duplicate_rows,
                      sum(column.missing for column in report.columns))
            for widget, value in zip(self.metrics, values, strict=True):
                widget.setText(f"{value:,}")
            fill_table(self.columns, ("Column", "Suggested", "Expected", "Missing", "Distinct", "Invalid", "Variants"),
                       [(c.name, c.suggested_type, c.selected_type, c.missing, c.distinct, c.invalid, c.spelling_groups) for c in report.columns])
            if report.columns:
                self.columns.selectRow(min(selected, len(report.columns) - 1))
            fill_table(self.duplicates, ("Data row", "Reason"), [(e.row, e.reason) for e in report.duplicate_examples])
        else:
            for widget in self.metrics:
                widget.setText("—")
            fill_table(self.columns, (), ())
            fill_table(self.duplicates, (), ())
        self.columns.blockSignals(False)
        self._show_score()
        self._column_selected()

    def _column(self):
        row = self.columns.currentRow()
        return self.report.columns[row] if self.report and 0 <= row < len(self.report.columns) else None

    def _column_selected(self):
        column = self._column()
        self.column_title.setText(f"{column.name} · issue examples" if column else "Column details")
        if column:
            setting = self.overrides.get(column.name, {})
            raw_type = setting.get("type", "")
            matched_type = next(
                (t for t in TYPES if t.casefold() == str(raw_type).casefold()),
                "Auto (suggested)",
            )
            self.kind.setCurrentText(matched_type)
            self.date_format.setCurrentIndex(max(0, self.date_format.findData(setting.get("date_format", ""))))
            fill_table(self.examples, ("Data row", "Value", "Issue"), [(e.row, repr(e.value), e.reason) for e in column.examples])
        else:
            self.kind.setCurrentIndex(0)
            self.date_format.setCurrentIndex(0)
            fill_table(self.examples, (), ())
        self.update_controls()

    def _save_type(self):
        column, source, project = self._column(), self._source(), self.project
        if not column or not source or not project:
            return
        overrides = dict(self.overrides)
        kind = self.kind.currentText()
        if kind == "Auto (suggested)":
            overrides.pop(column.name, None)
        else:
            overrides[column.name] = {"type": kind, "date_format": self.date_format.currentData() if kind == "Date" else ""}
        selected = self.columns.currentRow()

        def scan_save():
            report = scan_source(source, overrides)
            SourceStore(project).save_overrides(source, overrides)
            capture_profile(project, replace(source, overrides=overrides), report)
            return report

        def ready(report):
            self.overrides = overrides
            self.sources = [replace(s, overrides=overrides) if s.source_id == source.source_id else s
                            for s in self.sources]
            self.report = report
            self._show_report(selected)
            self.notice.setText("Type settings saved. Full scan updated; original values are unchanged.")

        self.run_task(scan_save, ready, "Checking and saving type settings…")

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        self.back.setVisible(not self.project)
        self.selection.setEnabled(enabled and bool(self.sources))
        self.scan.setEnabled(enabled and self._source() is not None)
        column = self._column()
        self.kind.setEnabled(enabled and column is not None)
        self.date_format.setEnabled(enabled and column is not None and self.kind.currentText() == "Date")
        self.save_type.setEnabled(enabled and column is not None)
        self.columns.setEnabled(not self.busy)
        self.assistant.setEnabled(enabled and self.report is not None and bool(self.open_draft) and bool(suggestions(self.report, self.overrides)))
