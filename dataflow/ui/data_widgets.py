"""Reusable data tables and background tasks for ingestion and profiling."""

import re

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from dataflow.ui.pages import Page, label


class DataTask(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, function, parent=None):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            result = self.function()
        except Exception as exc:  # noqa: BLE001 - worker boundary must report failures to UI
            self.failed.emit(str(exc) or type(exc).__name__)
        else:
            self.result.emit(result)


class DataPage(Page):
    """Own one task at a time. Discard results after a project switch."""

    def __init__(self, page):
        super().__init__(page)
        self.project = None
        self.task = None
        self.generation = 0
        self.notice = label("", "cardText", True)
        self.notice.setObjectName("dataNotice")

    @property
    def busy(self):
        return self.task is not None

    def run_task(self, function, on_result, message):
        if self.busy:
            return
        generation = self.generation
        self.notice.setText(message)
        self.task = DataTask(function, self)

        def completed(result):
            if generation == self.generation:
                try:
                    on_result(result)
                except Exception as exc:  # noqa: BLE001 - UI boundary
                    self.notice.setText(f"Could not display result: {exc}")

        def failed(message):
            if generation == self.generation:
                self.notice.setText(f"Could not complete: {message}")

        def finished():
            task, self.task = self.task, None
            task.deleteLater()
            self.update_controls()

        self.task.result.connect(completed)
        self.task.failed.connect(failed)
        self.task.finished.connect(finished)
        self.update_controls()
        self.task.start()


def data_table(name, height=250):
    table = QTableWidget()
    table.setObjectName(name)
    table.setAccessibleName(re.sub(r"(?<!^)(?=[A-Z])", " ", name).replace("_", " ").capitalize())
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setMinimumHeight(height)
    table.setMaximumHeight(height + 60)
    table.verticalHeader().setVisible(True)
    table.verticalHeader().setDefaultSectionSize(30)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    table.horizontalHeader().setDefaultSectionSize(135)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def fill_table(table, headers, rows):
    table.setUpdatesEnabled(False)
    try:
        table.setSortingEnabled(False)
        table.clear()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(list(headers))
        table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column_index, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setToolTip(str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_index, column_index, item)
    finally:
        table.setUpdatesEnabled(True)
