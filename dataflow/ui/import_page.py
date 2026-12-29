"""Configure a CSV or XLSX source, inspect a bounded preview, and save its settings."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.bulk_import import bulk_manifest
from dataflow.engine.excel_reader import list_sheets
from dataflow.engine.extra_readers import list_tables
from dataflow.engine.profiling import suggest_type
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint, preview_dataset
from dataflow.storage.sources import SourceStore
from dataflow.ui.bulk_import_dialog import BulkImportDialog
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, action, card, fields, label, make_button
from dataflow.ui.projects import OPERATION_ERRORS

DELIMITERS = {"Comma (,)": ",", "Semicolon (;)": ";", "Tab": "\t", "Pipe (|)": "|"}


def inspect_source(path, options):
    """Read preview and fingerprint in one consistent observation."""
    before = fingerprint(path)
    sample = preview_dataset(path, options)
    if fingerprint(path) != before:
        raise ReaderError("The source changed during preview. Try again.")
    return sample, before


class ImportPage(DataPage):
    def __init__(self, navigate, open_profile):
        super().__init__(PAGES["import"])
        self.setObjectName("importPage")
        self.saved = []
        self.preview = None
        self.digest = None
        self.preview_key = None
        self.source_id = None
        self.has_origins = False
        self.loading = False
        self.bulk_dialog = None
        self.back = action("Go to projects", "back_import", "projects", navigate)
        settings = card()
        layout = QVBoxLayout(settings)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Choose a source", "sectionHeading"))
        form = QFormLayout()
        self.sources = QComboBox()
        self.sources.setObjectName("savedSources")
        self.sources.setMinimumContentsLength(18)
        self.sources.currentIndexChanged.connect(self._select_saved)
        form.addRow("Saved source", self.sources)
        self.path = QLineEdit()
        self.path.setObjectName("sourcePath")
        self.path.setPlaceholderText("Choose CSV, XLSX, JSON, Parquet or SQLite")
        self.path.textChanged.connect(self._path_changed)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path, 1)
        self.browse = make_button("Browse…", "browseSource", self._browse)
        path_row.addWidget(self.browse)
        self.bulk_button = make_button("Bulk import…", "bulkImport", self._open_bulk)
        path_row.addWidget(self.bulk_button)
        form.addRow("File", path_row)
        self.encoding = QComboBox()
        self.encoding.addItems(["utf-8-sig", "utf-8", "cp1252", "latin-1", "utf-16"])
        self.encoding.setObjectName("encodingSelect")
        self.delimiter = QComboBox()
        self.delimiter.addItems(DELIMITERS)
        self.delimiter.setObjectName("delimiterSelect")
        self.header = QSpinBox()
        self.header.setObjectName("headerRow")
        self.header.setRange(0, 100000)
        self.header.setValue(1)
        self.header.setSpecialValueText("No header")
        self.sheet = QComboBox()
        self.sheet.setObjectName("sheetSelect")
        self.sheet.setMinimumContentsLength(10)
        self.load_sheets = make_button("Load sheets / tables", "loadSheets", self._load_sheets)
        sheet_row = QHBoxLayout()
        sheet_row.addWidget(self.sheet, 1)
        sheet_row.addWidget(self.load_sheets)
        form.addRow("Sheet / table", sheet_row)
        layout.addLayout(form)
        layout.addLayout(fields(
            ("Encoding", self.encoding), ("Delimiter", self.delimiter), ("Header row", self.header)
        ))
        self.hint = label(
            "Header row is 1-based. Choose 0 for generated column names.", "cardText", True
        )
        layout.addWidget(self.hint)
        buttons = QHBoxLayout()
        self.preview_button = make_button("Preview file", "previewSource", self._preview, primary=True)
        self.save_button = make_button("Save source", "saveSource", self._save)
        self.profile_button = make_button(
            "Go to data profile", "goProfile", lambda: open_profile(self.source_id)
        )
        self.origins_button = make_button("Batch origins", "bulkOrigins", self._show_origins)
        for button in (self.preview_button, self.save_button, self.profile_button, self.origins_button):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(self.back)
        layout.addLayout(buttons)
        layout.addWidget(self.notice)
        self.content.addWidget(settings)
        preview_card = card()
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(20, 20, 20, 20)
        preview_layout.addWidget(label("Data preview", "sectionHeading"))
        self.preview_detail = label("Choose a file to inspect up to 100 records.", "cardText", True)
        preview_layout.addWidget(self.preview_detail)
        self.table = data_table("previewTable", 300)
        preview_layout.addWidget(self.table)
        self.types = label("", "cardText", True)
        preview_layout.addWidget(self.types)
        self.content.addWidget(preview_card)
        self.content.addStretch()
        for control in (self.encoding, self.delimiter, self.sheet):
            control.currentIndexChanged.connect(self._invalidate)
        self.header.valueChanged.connect(self._invalidate)
        self.set_project(None)

    @property
    def busy(self):
        return super().busy or self.bulk_dialog is not None

    def _open_bulk(self):
        if self.busy or not self.project:
            return
        dialog = self.bulk_dialog = BulkImportDialog(self.project, self)

        def finished(_):
            self.bulk_dialog = None
            if dialog.published_source:
                source = dialog.published_source
                self.refresh_sources(source.source_id)
                self._select_saved()
                self.notice.setText(f"Combined source saved: {source.title}. Preview or open Data profile.")
            dialog.deleteLater()
            self.update_controls()

        dialog.finished.connect(finished)
        self.update_controls()
        dialog.open()

    def _show_origins(self):
        try:
            manifest = bulk_manifest(self.project, self.source_id)
        except (ValueError, *OPERATION_ERRORS) as exc:
            self.notice.setText(str(exc))
            return
        if not manifest:
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("Batch row origins")
        dialog.resize(760, 410)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Combined data rows map to the input's logical data rows.", "cardText", True))
        table = data_table("bulkOriginTable", 260)
        rows = [(entry["path"], entry["options"]["sheet"] or "—", entry["first_row"],
                 entry["first_row"] + entry["row_count"] - 1 if entry["row_count"] else "—",
                 entry["row_count"]) for entry in manifest["inputs"]]
        fill_table(table, ("Input file", "Sheet", "First output row", "Last output row", "Rows"), rows)
        layout.addWidget(table)
        layout.addWidget(make_button("Close", "closeBulkOrigins", dialog.accept))
        dialog.exec()

    def _refresh_origins_flag(self):
        try:
            self.has_origins = bool(
                self.project and self.source_id and bulk_manifest(self.project, self.source_id)
            )
        except (ValueError, *OPERATION_ERRORS):
            self.has_origins = False

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.generation += 1
        self.project = project
        self.source_id = None
        self.has_origins = False
        self.loading = True
        self.path.clear()
        self.sheet.clear()
        self.encoding.setCurrentIndex(0)
        self.delimiter.setCurrentIndex(0)
        self.header.setValue(1)
        self.loading = False
        self._invalidate()
        self.refresh_sources()
        self.notice.setText(
            "Open a project to import data." if not project else "Choose a file or saved source."
        )
        self.update_controls()

    def refresh_sources(self, selected_id=None):
        self.loading = True
        self.sources.clear()
        self.sources.addItem("New source", None)
        try:
            self.saved = SourceStore(self.project).list_sources() if self.project else []
            for source in self.saved:
                self.sources.addItem(source.title, source.source_id)
            self.sources.setCurrentIndex(
                max(0, self.sources.findData(selected_id or self.source_id))
            )
            self.source_id = self.sources.currentData()
        except (ValueError, *OPERATION_ERRORS) as exc:
            self.saved = []
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._refresh_origins_flag()
        self.update_controls()

    def _select_saved(self):
        if self.loading:
            return
        self.source_id = self.sources.currentData()
        self._refresh_origins_flag()
        source = next((s for s in self.saved if s.source_id == self.source_id), None)
        self.loading = True
        self.path.setText(str(source.path) if source else "")
        self.sheet.clear()
        self.encoding.setCurrentText(source.options.encoding if source else "utf-8-sig")
        self.delimiter.setCurrentText(
            next(
                (k for k, v in DELIMITERS.items() if source and v == source.options.delimiter),
                "Comma (,)",
            )
        )
        self.header.setValue(source.options.header_row if source else 1)
        if source and (source.options.sheet or source.options.table):
            self.sheet.addItem(source.options.sheet or source.options.table)
        self.loading = False
        self._invalidate()
        if source:
            self.notice.setText(
                "Saved source loaded. Preview to check the current file."
                if source.path.is_file()
                else "Source file not found. Browse to its new location, then preview and save to relink it."
            )

    def _path_changed(self):
        if not self.loading:
            self.sheet.clear()
            self._invalidate()

    def _invalidate(self, *_):
        if self.loading:
            return
        self.preview = self.digest = self.preview_key = None
        fill_table(self.table, (), ())
        self.types.clear()
        self.preview_detail.setText("Choose Preview file to inspect up to 100 records.")
        self.update_controls()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose data file",
            self.path.text(),
            "Data files (*.csv *.xlsx *.json *.parquet *.sqlite *.sqlite3 *.db)",
        )
        if path:
            self.path.setText(path)
            if Path(path).suffix.lower() in (".xlsx", ".sqlite", ".sqlite3", ".db"):
                self._load_sheets()

    def _load_sheets(self):
        path = self.path.text().strip()
        selected = self.sheet.currentText()
        sqlite = Path(path).suffix.lower() in (".sqlite", ".sqlite3", ".db")

        def ready(names):
            self.sheet.clear()
            self.sheet.addItems(names)
            if selected in names:
                self.sheet.setCurrentText(selected)
            self.notice.setText(
                "Choose a SQLite table, then preview."
                if sqlite
                else "Choose a worksheet, then preview the file. Formula cells use Excel's saved cached values."
            )

        self.run_task(
            lambda: list_tables(path) if sqlite else list_sheets(path),
            ready,
            "Reading source sections.",
        )

    def options(self):
        suffix = Path(self.path.text()).suffix.lower()
        section = self.sheet.currentText() or None
        return ReadOptions(
            self.encoding.currentText(),
            DELIMITERS[self.delimiter.currentText()],
            self.header.value() if suffix in (".csv", ".xlsx") else 1,
            section if suffix == ".xlsx" else None,
            section if suffix in (".sqlite", ".sqlite3", ".db") else None,
        )

    def _preview(self):
        path, options = Path(self.path.text().strip()), self.options()
        if path.suffix.lower() in (".sqlite", ".sqlite3", ".db") and not options.table:
            self.notice.setText("Load tables and select a SQLite table first.")
            return
        if path.suffix.lower() == ".xlsx" and not options.sheet:
            self.notice.setText("Load sheets and select a worksheet first.")
            return
        self._invalidate()

        def ready(result):
            from collections import Counter

            self.preview, self.digest = result
            self.preview_key = (path, options)
            fill_table(self.table, self.preview.columns, self.preview.rows)
            scope = (
                "first 100 rows; more rows exist"
                if self.preview.truncated
                else f"{len(self.preview.rows)} rows"
            )
            self.preview_detail.setText(
                f"{scope} · {len(self.preview.columns)} columns · raw values"
            )
            suggestions = []
            for index, name in enumerate(self.preview.columns[:12]):
                values = Counter(row[index] for row in self.preview.rows if row[index].strip())
                suggestions.append(f"{name}: {suggest_type(values)}")
            extra = len(self.preview.columns) - len(suggestions)
            suffix = f"  |  {extra} more in Data profile" if extra else ""
            self.types.setText("Sample type suggestions: " + "  |  ".join(suggestions) + suffix)
            self.notice.setText(
                "Source revision differs. Review SchemaGuard before saving changes."
                if any(s.source_id == self.source_id and (s.fingerprint != self.digest or s.columns != self.preview.columns) for s in self.saved)
                else "Preview ready. Save source to make it available for full profiling."
            )

        self.run_task(lambda: inspect_source(path, options), ready, "Reading source preview…")

    def _save(self):
        if not self.preview or not self.preview_key or not self.project:
            return
        path, options = self.preview_key
        project, columns, digest, source_id = (
            self.project,
            self.preview.columns,
            self.digest,
            self.source_id,
        )

        def save():
            if fingerprint(path) != digest:
                raise ReaderError("Source changed after preview. Preview again before saving.")
            return SourceStore(project).save(path, options, digest, columns, source_id=source_id)

        def ready(source):
            self.source_id = source.source_id
            self.refresh_sources(source.source_id)
            self.notice.setText(f"Saved {source.title}. Open Data profile to scan all rows.")

        self.run_task(save, ready, "Saving source settings…")

    def update_controls(self):
        enabled = bool(self.project and not self.busy)
        suffix = Path(self.path.text().strip()).suffix.lower()
        sections = suffix in (".xlsx", ".sqlite", ".sqlite3", ".db")
        self.back.setVisible(not self.project)
        for control in (self.sources, self.path, self.browse, self.header, self.bulk_button):
            control.setEnabled(enabled)
        self.header.setEnabled(enabled and suffix in (".csv", ".xlsx"))
        self.encoding.setEnabled(enabled and suffix == ".csv")
        self.delimiter.setEnabled(enabled and suffix == ".csv")
        self.sheet.setEnabled(enabled and sections)
        self.load_sheets.setEnabled(enabled and sections)
        self.preview_button.setEnabled(enabled and bool(self.path.text().strip()))
        self.save_button.setEnabled(enabled and self.preview is not None)
        self.profile_button.setEnabled(enabled and bool(self.saved))
        self.origins_button.setVisible(self.has_origins)
        self.origins_button.setEnabled(enabled and self.has_origins)
