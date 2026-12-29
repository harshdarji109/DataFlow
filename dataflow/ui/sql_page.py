"""SQL query editor, dataset browser, history and result export."""

import re
from itertools import pairwise
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
)

from dataflow.engine.sql_workspace import execute_query, query_datasets
from dataflow.reports.exporters import export_query
from dataflow.storage.analytics import quote
from dataflow.storage.queries import QueryStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, label, make_button
from dataflow.ui.theme import SQL_COMMENT_COLOR, SQL_KEYWORD_COLOR, SQL_STRING_COLOR


class SqlHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text):
        patterns = (
            (
                r"\b(SELECT|FROM|WHERE|WITH|AS|JOIN|ON|AND|OR|GROUP|BY|ORDER|HAVING|LIMIT|OFFSET|DISTINCT|UNION|CASE|WHEN|THEN|ELSE|END|CAST|SUM|COUNT|AVG|MIN|MAX|NULL|DESC|ASC)\b",
                SQL_KEYWORD_COLOR,
            ),
            (r"'(?:''|[^'])*'", SQL_STRING_COLOR),
            (r"--.*$", SQL_COMMENT_COLOR),
        )
        for pattern, color in patterns:
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            for match in re.finditer(pattern, text, re.IGNORECASE):
                self.setFormat(match.start(), match.end() - match.start(), style)


class SqlPage(DataPage):
    def __init__(self):
        super().__init__(PAGES["sql"])
        self.datasets = []
        self.result = None
        self.page = 0
        self.cancelled = Event()
        self.query_active = False
        self.loading = False
        self.dirty = False
        self.history_items = []
        top = QHBoxLayout()
        explorer = card()
        layout = QVBoxLayout(explorer)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("Datasets", "sectionHeading"))
        layout.addWidget(label("Check the tables to include in your query.", "cardText", True))
        self.tables = QListWidget()
        self.tables.setObjectName("sqlDatasets")
        self.tables.setMinimumHeight(110)
        self.tables.setMaximumHeight(145)
        self.tables.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tables.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tables.setStyleSheet(
            "QListWidget::indicator:unchecked { border: 1px solid #a5b3c2; border-radius: 3px; background: white; }"
        )
        self.tables.currentRowChanged.connect(self._show_schema)
        self.tables.itemChanged.connect(self.update_controls)
        self.schema = data_table("sqlSchema", 90)
        self.explorer_tabs = QTabWidget()
        self.explorer_tabs.setFixedHeight(175)
        self.explorer_tabs.addTab(self.tables, "Sources and runs")
        self.explorer_tabs.addTab(self.schema, "Columns")
        layout.addWidget(self.explorer_tabs)
        self.alias = QLineEdit()
        self.alias.setObjectName("sqlTableName")
        self.alias.setAccessibleName("Selected SQL table name")
        self.alias.setReadOnly(True)
        self.alias.setPlaceholderText("Select a dataset to copy its SQL table name")
        layout.addWidget(self.alias)
        self.insert = make_button("Use SELECT", "sqlInsertSelect", self._insert_select)
        layout.addWidget(self.insert)
        top.addWidget(explorer, 2)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("SQL editor", "sectionHeading"))
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("sqlEditor")
        self.editor.setAccessibleName("SQL query editor")
        self.editor.setPlaceholderText("SELECT * FROM selected_table LIMIT 100;")
        self.editor.setMinimumHeight(150)
        self.editor.setMaximumHeight(210)
        self.editor.setStyleSheet("font-family: Consolas, monospace; font-size: 14px;")
        self.highlighter = SqlHighlighter(self.editor.document())
        layout.addWidget(self.editor, 1)
        buttons = QHBoxLayout()
        self.run = make_button("Run query", "sqlRun", self._run, primary=True)
        self.cancel = make_button("Cancel query", "sqlCancel", self._cancel)
        self.save = make_button("Save query…", "sqlSave", self._save)
        for button in (self.run, self.cancel, self.save):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.history = QComboBox()
        self.history.setObjectName("sqlHistory")
        self.history.setMinimumContentsLength(14)
        history_row = QHBoxLayout()
        history_row.addWidget(self.history, 1)
        self.load = make_button("Load", "sqlLoad", self._load)
        history_row.addWidget(self.load)
        layout.addLayout(history_row)
        layout.addWidget(self.notice)
        top.addWidget(panel, 3)
        self.content.addLayout(top)
        results = card()
        layout = QVBoxLayout(results)
        layout.setContentsMargins(16, 16, 16, 16)
        header = QHBoxLayout()
        header.addWidget(label("Query results", "sectionHeading"))
        header.addStretch()
        self.format = QComboBox()
        self.format.addItems(["CSV", "XLSX", "Parquet"])
        self.export = make_button("Export results…", "sqlExport", self._export)
        header.addWidget(self.format)
        header.addWidget(self.export)
        layout.addLayout(header)
        self.summary = label("Run a query to view results.", "cardText", True)
        layout.addWidget(self.summary)
        self.table = data_table("sqlResults", 230)
        layout.addWidget(self.table)
        paging = QHBoxLayout()
        self.previous = make_button("Previous", "sqlPrevious", lambda: self._show_page(-1))
        self.next = make_button("Next", "sqlNext", lambda: self._show_page(1))
        self.page_label = label("", "cardText")
        for widget in (self.previous, self.page_label, self.next):
            paging.addWidget(widget)
        paging.addStretch()
        layout.addLayout(paging)
        self.content.addWidget(results)
        self.content.addStretch()
        self.editor.textChanged.connect(self._editor_changed)
        self.history.currentIndexChanged.connect(self.update_controls)

        tab_chain = (
            self.tables,
            self.alias,
            self.insert,
            self.editor,
            self.run,
            self.cancel,
            self.save,
            self.history,
            self.load,
            self.format,
            self.export,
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

    def _editor_changed(self):
        if not self.loading:
            self.dirty = bool(self.editor.toPlainText().strip())
        self.update_controls()

    def _confirm_discard(self):
        if self.loading or not self.dirty or not self.editor.toPlainText().strip():
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved SQL changes",
            "Replace the current SQL query?",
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
        self.loading = True
        self.tables.clear()
        self.editor.clear()
        self.dirty = False
        self.result = None
        self.page = 0
        fill_table(self.table, (), ())
        self.summary.setText("Run a query to view results.")
        self.page_label.clear()
        self.loading = False
        self.refresh_sources()

    def _selection(self):
        return tuple(
            tuple(self.tables.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.tables.count())
            if self.tables.item(i).checkState() == Qt.CheckState.Checked
        )

    def refresh_sources(self):
        if self.busy:
            return
        selected = set(self._selection())
        self.loading = True
        self.tables.clear()
        self.datasets = []
        try:
            self.datasets = query_datasets(self.project) if self.project else []
            for dataset in self.datasets:
                item = QListWidgetItem(dataset.title)
                item.setToolTip(f"{dataset.title}\nSQL table: {dataset.alias}")
                item.setData(Qt.ItemDataRole.UserRole, dataset.key)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if dataset.key in selected else Qt.CheckState.Unchecked
                )
                self.tables.addItem(item)
            if self.datasets:
                self.tables.setCurrentRow(0)
                if not self.editor.toPlainText().strip():
                    self._insert_select(confirm=False)
            self.notice.setText(
                "Select data and run a read-only query."
                if self.project
                else "Open a project to use SQL Workspace."
            )
        except Exception as exc:  # noqa: BLE001 - unavailable project data is shown on the page
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._show_schema()
        self._refresh_history()
        self.update_controls()

    def _show_schema(self, *_):
        index = self.tables.currentRow()
        if 0 <= index < len(self.datasets):
            dataset = self.datasets[index]
            fill_table(
                self.schema,
                ("Column", "SQL type"),
                list(zip(dataset.columns, dataset.types, strict=True)),
            )
            self.schema.setToolTip(f"SQL table: {dataset.alias}")
            self.alias.setText(quote(dataset.alias))
        else:
            fill_table(self.schema, (), ())
            self.alias.clear()
        self.update_controls()

    def _insert_select(self, *, confirm=True):
        index = self.tables.currentRow()
        if 0 <= index < len(self.datasets):
            if confirm and not self._confirm_discard():
                return
            self.tables.item(index).setCheckState(Qt.CheckState.Checked)
            self.loading = True
            try:
                self.editor.setPlainText(
                    f"SELECT * FROM {quote(self.datasets[index].alias)} LIMIT 100;"
                )
                self.dirty = False
            finally:
                self.loading = False
            self.update_controls()

    def _refresh_history(self):
        self.history.blockSignals(True)
        self.history.clear()
        self.history.addItem("Saved queries / history", None)
        self.history_items = []
        try:
            if self.project:
                self.history_items = QueryStore(self.project).list()
                for item in self.history_items:
                    title = (
                        item.name
                        or f"{item.status.title()} · {item.sql.replace(chr(10), ' ')[:56]}"
                    )
                    self.history.addItem(title, item.query_id)
        except Exception as exc:  # noqa: BLE001 - report unavailable query metadata
            self.notice.setText(str(exc))
        finally:
            self.history.blockSignals(False)
        self.update_controls()

    def _load(self):
        item = next(
            (i for i in self.history_items if i.query_id == self.history.currentData()), None
        )
        if not item:
            return
        if not self._confirm_discard():
            return
        self.loading = True
        try:
            self.editor.setPlainText(item.sql)
            self.dirty = False
        finally:
            self.loading = False
        selected = set(item.selection)
        for index in range(self.tables.count()):
            widget = self.tables.item(index)
            widget.setCheckState(
                Qt.CheckState.Checked
                if tuple(widget.data(Qt.ItemDataRole.UserRole)) in selected
                else Qt.CheckState.Unchecked
            )
        missing = selected - set(self._selection())
        self.notice.setText(
            "Some saved query datasets are unavailable. Select replacements."
            if missing
            else "Query loaded."
        )
        self.update_controls()

    def _save(self):
        name, accepted = QInputDialog.getText(self, "Save SQL query", "Name")
        if accepted:
            self.save_query(name)

    def save_query(self, name):
        try:
            QueryStore(self.project).save(name, self.editor.toPlainText(), self._selection())
        except Exception as exc:  # noqa: BLE001 - report storage errors
            self.notice.setText(str(exc))
        else:
            self.dirty = False
            self._refresh_history()
            self.notice.setText(f"Saved query: {name.strip()}")

    def _run(self):
        if not self.project or self.busy:
            return
        self.dirty = False
        project, selection, sql = self.project, self._selection(), self.editor.toPlainText()
        self.result = None
        self.page = 0
        fill_table(self.table, (), ())
        self.summary.setText("Executing query…")
        self.page_label.clear()
        self.cancelled.clear()
        self.query_active = True
        self.run_task(
            lambda: execute_query(project, selection, sql, cancel=self.cancelled.is_set),
            self._ready,
            "Running read-only SQL…",
        )
        self.task.finished.connect(self._query_finished)

    def _query_finished(self):
        self.query_active = False
        if self.result is None:
            self.summary.setText("No query result available.")
        self._refresh_history()

    def _cancel(self):
        self.cancelled.set()
        self.notice.setText("Cancelling query…")

    def _ready(self, result):
        self.result = result
        self.page = 0
        self._show_page()
        self.notice.setText("Query completed.")

    def _show_page(self, change=0):
        if self.result:
            count = len(self.result.rows)
            self.page = min(max(0, self.page + change), max(0, (count - 1) // 100))
            start = self.page * 100
            rows = [
                ["NULL" if v is None else v for v in row]
                for row in self.result.rows[start : start + 100]
            ]
            fill_table(self.table, self.result.columns, rows)
            self.summary.setText(
                f"{count:,} rows {'(result capped)' if self.result.truncated else ''} · {len(self.result.columns)} columns · {self.result.elapsed:.2f}s"
            )
            self.page_label.setText(
                f"{start + 1 if count else 0}–{min(start + 100, count)} of {count:,}"
            )
        self.update_controls()

    def _export(self):
        extension = self.format.currentText().lower()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export SQL result",
            f"query-result.{extension}",
            f"{extension.upper()} (*.{extension})",
        )
        if path:
            if not Path(path).suffix:
                path += f".{extension}"
            self.export_to(path, overwrite=Path(path).exists())

    def export_to(self, path, *, overwrite=False):
        if not self.result or self.busy:
            return
        project, result = self.project, self.result
        self.query_active = False
        self.run_task(
            lambda: export_query(project, result, path, overwrite=overwrite),
            lambda saved: self.notice.setText(f"Export saved: {saved}"),
            "Exporting query result…",
        )

    def update_controls(self, *_):
        if self.loading:
            return
        enabled = bool(self.project and not self.busy)
        for widget in (self.editor, self.tables, self.history, self.format):
            widget.setEnabled(enabled)
        self.run.setEnabled(enabled and bool(self.editor.toPlainText().strip()))
        self.save.setEnabled(self.run.isEnabled())
        self.insert.setEnabled(enabled and self.tables.currentRow() >= 0)
        self.load.setEnabled(enabled and self.history.currentData() is not None)
        self.cancel.setEnabled(self.busy and self.query_active)
        self.export.setEnabled(enabled and self.result is not None)
        self.previous.setEnabled(enabled and self.result is not None and self.page > 0)
        self.next.setEnabled(
            enabled and self.result is not None and (self.page + 1) * 100 < len(self.result.rows)
        )
