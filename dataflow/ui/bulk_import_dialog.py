"""Bulk import configuration, column mapping and preview."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from dataflow.engine.bulk_import import inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.excel_reader import list_sheets
from dataflow.engine.readers import ReaderError, ReadOptions
from dataflow.ui.data_widgets import DataTask, data_table, fill_table
from dataflow.ui.pages import fields, label, make_button


class BulkImportDialog(QDialog):
    inspection_progress = Signal(int, str)

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.task = None
        self._sheet_tasks = []
        self.cancelled = Event()
        self.files = ()
        self.plan = None
        self.published_source = None
        self.loading = False
        self.setWindowTitle("Bulk import")
        self.resize(880, 600)
        self.setMinimumSize(650, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(label("Combine CSV or Excel files", "sectionHeading"))
        layout.addWidget(
            label(
                "Files are appended in the listed order. Missing columns are filled with blanks.",
                "cardText",
                True,
            )
        )
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        inputs = QWidget()
        box = QVBoxLayout(inputs)
        actions = QHBoxLayout()
        self.add_files = make_button("Add files…", "bulkAddFiles", self._choose_files)
        self.add_folder = make_button("Add folder…", "bulkAddFolder", self._choose_folder)
        self.remove = make_button("Remove selected", "bulkRemove", self._remove)
        for button in (self.add_files, self.add_folder, self.remove):
            actions.addWidget(button)
        actions.addStretch()
        box.addLayout(actions)
        self.file_table = data_table("bulkFiles", 190)
        self.file_table.setColumnCount(4)
        self.file_table.setHorizontalHeaderLabels(["File", "Worksheet", "Header row", "Rows"])
        self.file_table.setColumnWidth(0, 300)
        self.file_table.setColumnWidth(1, 130)
        self.file_table.verticalHeader().setDefaultSectionSize(40)
        self.file_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        box.addWidget(self.file_table)
        self.encoding = QComboBox()
        self.encoding.addItems(["utf-8-sig", "utf-8", "cp1252", "latin-1", "utf-16"])
        self.delimiter = QComboBox()
        for name, value in (("Comma", ","), ("Semicolon", ";"), ("Tab", "\t"), ("Pipe", "|")):
            self.delimiter.addItem(name, value)
        box.addLayout(fields(("CSV encoding", self.encoding), ("CSV delimiter", self.delimiter)))
        self.inspect = make_button("Inspect files", "bulkInspect", self._inspect, primary=True)
        box.addWidget(self.inspect)
        box.addStretch()
        self.tabs.addTab(inputs, "Files")
        mapping = QWidget()
        box = QVBoxLayout(mapping)
        box.addWidget(
            label(
                "Edit target names to align renamed columns. Each file must have unique target names.",
                "cardText",
                True,
            )
        )
        self.mapping = data_table("bulkMapping", 250)
        self.mapping.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        box.addWidget(self.mapping)
        self.preview_button = make_button(
            "Preview mapping", "bulkPreview", self._preview, primary=True
        )
        box.addWidget(self.preview_button)
        box.addStretch()
        self.tabs.addTab(mapping, "Column mapping")
        preview = QWidget()
        box = QVBoxLayout(preview)
        self.summary = label("", "cardText", True)
        box.addWidget(self.summary)
        self.preview_table = data_table("bulkPreviewTable", 250)
        box.addWidget(self.preview_table)
        self.name = QLineEdit("Combined data")
        self.name.setMaxLength(80)
        box.addLayout(fields(("Combined source name", self.name)))
        box.addStretch()
        self.tabs.addTab(preview, "Preview")
        self.notice = label("Choose files or a folder.", "dataNotice", True)
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        self.cancel = make_button("Cancel operation", "bulkCancel", self._cancel)
        self.close_button = make_button("Close", "bulkClose", self.reject)
        self.publish = make_button(
            "Publish combined source", "bulkPublish", self._publish, primary=True
        )
        actions.addWidget(self.cancel)
        actions.addStretch()
        actions.addWidget(self.close_button)
        actions.addWidget(self.publish)
        layout.addLayout(actions)
        self.encoding.currentTextChanged.connect(self._invalidate)
        self.delimiter.currentIndexChanged.connect(self._invalidate)
        self.mapping.itemChanged.connect(self._mapping_changed)
        self.name.textChanged.connect(self.update_controls)
        self.file_table.itemSelectionChanged.connect(self.update_controls)
        self.inspection_progress.connect(self._inspection_progress)
        self.update_controls()

    def _choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose files", "", "Data (*.csv *.xlsx)")
        self.add_paths(paths)

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose folder")
        if folder:
            self.add_paths(
                sorted(
                    (
                        p
                        for p in Path(folder).iterdir()
                        if p.is_file() and p.suffix.lower() in (".csv", ".xlsx")
                    ),
                    key=lambda p: p.name.casefold(),
                )
            )

    def add_paths(self, paths):
        pending_xlsx = []
        for value in paths:
            path = Path(value).resolve()
            if path.suffix.lower() not in (".csv", ".xlsx"):
                continue
            row = self.file_table.rowCount()
            self.file_table.insertRow(row)
            item = QTableWidgetItem(str(path))
            item.setToolTip(str(path))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.file_table.setItem(row, 0, item)
            sheets = QComboBox()
            is_xlsx = path.suffix.lower() == ".xlsx"
            if is_xlsx:
                sheets.addItem("Loading sheets…", None)
                sheets.setEnabled(False)
                pending_xlsx.append((sheets, path))
            else:
                sheets.addItem("—", None)
                sheets.setEnabled(False)
            sheets.currentIndexChanged.connect(self._invalidate)
            self.file_table.setCellWidget(row, 1, sheets)
            header = QSpinBox()
            header.setRange(0, 100000)
            header.setValue(1)
            header.valueChanged.connect(self._invalidate)
            self.file_table.setCellWidget(row, 2, header)
            self.file_table.setItem(row, 3, QTableWidgetItem("Pending"))
        self._invalidate()
        if pending_xlsx:
            self._load_sheets_async(pending_xlsx)

    def _load_sheets_async(self, pending_xlsx):
        targets = [(combo, path) for combo, path in pending_xlsx]

        def worker():
            results = []
            for _combo, path in targets:
                try:
                    results.append((path, list_sheets(path), None))
                except (OSError, ReaderError) as exc:
                    results.append((path, (), str(exc)))
            return results

        def apply_results(results):
            for (combo, path), (_p, names, error) in zip(targets, results, strict=True):
                try:
                    combo.blockSignals(True)
                    combo.clear()
                    if error:
                        self.notice.setText(f"{path.name}: {error}")
                    else:
                        combo.addItems(names)
                        combo.setEnabled(True)
                except RuntimeError:
                    continue
                finally:
                    try:
                        combo.blockSignals(False)
                    except RuntimeError:
                        pass
            self.update_controls()

        task = DataTask(worker, self)
        self._sheet_tasks.append(task)

        def finished():
            if task in self._sheet_tasks:
                self._sheet_tasks.remove(task)
            task.deleteLater()

        task.result.connect(apply_results)
        task.finished.connect(finished)
        task.start()

    def _remove(self):
        for row in sorted({item.row() for item in self.file_table.selectedItems()}, reverse=True):
            self.file_table.removeRow(row)
        self._invalidate()

    def _invalidate(self, *_):
        self.files, self.plan = (), None
        self.loading = True
        fill_table(self.mapping, (), ())
        fill_table(self.preview_table, (), ())
        self.loading = False
        for row in range(self.file_table.rowCount()):
            self.file_table.setItem(row, 3, QTableWidgetItem("Pending"))
        self.update_controls()

    def _mapping_changed(self, *_):
        if not self.loading:
            self.plan = None
            self.update_controls()

    def _inputs(self):
        inputs = []
        for row in range(self.file_table.rowCount()):
            path = Path(self.file_table.item(row, 0).text())
            combo = self.file_table.cellWidget(row, 1)
            sheet = (
                combo.currentText()
                if path.suffix.lower() == ".xlsx" and combo.isEnabled() and combo.count() > 0
                else None
            )
            inputs.append(
                (
                    path,
                    ReadOptions(
                        self.encoding.currentText(),
                        self.delimiter.currentData(),
                        self.file_table.cellWidget(row, 2).value(),
                        sheet,
                    ),
                )
            )
        return inputs

    def _inspect(self):
        inputs = self._inputs()
        self._invalidate()

        def worker():
            resolved = []
            for path, opts in inputs:
                if path.suffix.lower() == ".xlsx" and opts.sheet is None:
                    try:
                        names = list_sheets(path)
                        if names:
                            opts = ReadOptions(
                                opts.encoding, opts.delimiter, opts.header_row, names[0]
                            )
                    except (OSError, ReaderError):
                        pass
                resolved.append((path, opts))
            return inspect_bulk(
                resolved, cancel=self.cancelled.is_set, progress=self.inspection_progress.emit
            )

        self._task(
            worker,
            self._inspected,
            "Inspecting files…",
        )

    def _inspection_progress(self, index, status):
        item = QTableWidgetItem(status)
        item.setToolTip(status)
        self.file_table.setItem(index, 3, item)

    def _inspected(self, files):
        self.files = files
        rows = []
        self.loading = True
        for index, file in enumerate(files):
            self.file_table.setItem(index, 3, QTableWidgetItem(str(file.count)))
            rows.extend(
                (f"{index + 1}. {file.path.name}", column, column) for column in file.columns
            )
        fill_table(self.mapping, ("Input", "Original column", "Target column"), rows)
        self.mapping.setColumnWidth(0, 245)
        self.mapping.setColumnWidth(1, 190)
        for row in range(self.mapping.rowCount()):
            item = self.mapping.item(row, 2)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.loading = False
        self._preview()
        self.tabs.setCurrentIndex(1)
        self.notice.setText("Inspection complete. Review column mappings, then preview or publish.")

    def _preview(self):
        mappings, row = [], 0
        try:
            for file in self.files:
                mapping = {}
                for column in file.columns:
                    mapping[column] = self.mapping.item(row, 2).text()
                    row += 1
                mappings.append(mapping)
            self.plan = plan_bulk(self.files, mappings)
        except ReaderError as exc:
            self.plan = None
            self.notice.setText(str(exc))
        else:
            fill_table(self.preview_table, self.plan.columns, self.plan.sample)
            self.summary.setText(
                f"{self.plan.count:,} rows · {len(self.plan.columns)} columns · preview of up to 100 rows"
            )
            self.tabs.setCurrentIndex(2)
            self.notice.setText("Review the preview, then publish the combined source.")
        self.update_controls()

    def _publish(self):
        plan, name = self.plan, self.name.text()
        if plan:
            self._task(
                lambda: publish_bulk(self.project, plan, name, cancel=self.cancelled.is_set),
                self._published,
                "Publishing combined source…",
            )

    def _published(self, source):
        self.published_source = source

    def _task(self, function, ready, message):
        self.cancelled.clear()
        self.notice.setText(message)
        task = self.task = DataTask(function, self)
        task.result.connect(ready)
        task.failed.connect(self.notice.setText)
        task.finished.connect(self._finished)
        self.update_controls()
        task.start()

    def _finished(self):
        task, self.task = self.task, None
        task.deleteLater()
        self.update_controls()
        if self.published_source:
            self.accept()

    def _cancel(self):
        self.cancelled.set()
        self.notice.setText("Cancelling operation…")

    def _wait_sheet_tasks(self):
        for task in list(self._sheet_tasks):
            if task.isRunning():
                task.wait(5000)

    def reject(self):
        if self.task:
            self._cancel()
        else:
            self._wait_sheet_tasks()
            super().reject()

    def closeEvent(self, event):
        self._wait_sheet_tasks()
        super().closeEvent(event)

    def update_controls(self, *_):
        idle = self.task is None
        for control in (self.tabs, self.add_files, self.add_folder, self.encoding, self.delimiter):
            control.setEnabled(idle)
        self.remove.setEnabled(idle and bool(self.file_table.selectedItems()))
        self.inspect.setEnabled(idle and self.file_table.rowCount() > 0)
        self.preview_button.setEnabled(idle and bool(self.files))
        self.publish.setEnabled(idle and self.plan is not None and bool(self.name.text().strip()))
        self.cancel.setEnabled(not idle)
        self.close_button.setEnabled(idle)
