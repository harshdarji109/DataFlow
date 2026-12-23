"""Read-only row outcomes for the completed run selected on Overview."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
)

from dataflow.ui.data_widgets import data_table, fill_table
from dataflow.ui.pages import action, card, label


class RunReviewDialog(QDialog):
    PAGE_SIZE = 100

    def __init__(self, store, run, parent):
        super().__init__(parent)
        self.setObjectName("overviewRunReview")
        self.setWindowTitle("Run review")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(min(1120, self.screen().availableGeometry().width() - 48), 620)
        self.store, self.run = store, run
        self.counts = {None: run.input_count, "accepted": run.accepted, "excluded": run.excluded}
        self.outcome = "excluded"
        self.offset = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        layout.addWidget(label(run.name, "pageHeading", True))
        layout.addWidget(label(f"{run.source} · Version {run.version_no}", "cardText", True))

        content = QHBoxLayout()
        content.setSpacing(16)
        table_card = card()
        body = QVBoxLayout(table_card)
        body.setContentsMargins(16, 16, 16, 16)
        body.addWidget(label("Row outcomes", "sectionHeading"))
        filters = QHBoxLayout()
        self.filters = QButtonGroup(self)
        for name, status in (("All", None), ("Accepted", "accepted"), ("Excluded", "excluded")):
            button = action(
                f"{name} {self.counts[status]:,}",
                f"review_{name.lower()}",
                status,
                self._filter,
            )
            button.setCheckable(True)
            self.filters.addButton(button)
            button.setChecked(status == self.outcome)
            filters.addWidget(button)
        filters.addStretch()
        body.addLayout(filters)
        self.table = data_table("overviewReviewTable", 220)
        self.table.setMaximumHeight(16777215)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        body.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.range_label = label("", "cardText", True)
        footer.addWidget(self.range_label, 1)
        self.previous = action("Previous", "reviewPrevious", -1, self._page)
        self.next = action("Next", "reviewNext", 1, self._page)
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        body.addLayout(footer)
        content.addWidget(table_card, 1)

        summary = card()
        summary.setMinimumWidth(180)
        info = QVBoxLayout(summary)
        info.setContentsMargins(16, 16, 16, 16)
        info.addWidget(label("Run summary", "sectionHeading"))
        for name, status in (
            ("Input rows", None),
            ("Accepted", "accepted"),
            ("Excluded", "excluded"),
        ):
            line = QHBoxLayout()
            line.addWidget(label(name, "cardText"), 1)
            line.addWidget(label(f"{self.counts[status]:,}", "cardHeading"))
            info.addLayout(line)
        info.addWidget(
            label(
                "Excluded rows show original values. Accepted rows show the cleaned results.",
                "cardText",
                True,
            )
        )
        content.addWidget(summary, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(content, 1)
        close = action("Close", "closeRunReview", None, lambda _: self.close())
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        self._refresh()
        self.filters.checkedButton().setFocus()

    def _filter(self, status):
        self.outcome, self.offset = status, 0
        self._refresh()

    def _page(self, direction):
        self.offset += direction * self.PAGE_SIZE
        self._refresh()

    def _refresh(self):
        total = self.counts[self.outcome]
        try:
            columns, records = self.store.review_rows(
                self.run, status=self.outcome, limit=self.PAGE_SIZE, offset=self.offset
            )
        except Exception as exc:  # noqa: BLE001 - snapshot display boundary
            fill_table(self.table, (), ())
            self.range_label.setText(f"Could not load rows: {exc}")
            self.previous.setEnabled(False)
            self.next.setEnabled(False)
            return

        fill_table(
            self.table,
            ("Source row", "Outcome", "Reason", *columns),
            [
                (
                    number,
                    "Accepted · flagged" if status == "accepted" and flagged else status.title(),
                    reason or "",
                    *(v if v is not None else "" for v in values),
                )
                for number, status, flagged, reason, values in records
            ],
        )
        self.table.setColumnWidth(0, 88)
        self.table.setColumnWidth(1, 124 if any(row[2] for row in records) else 92)
        self.table.setColumnWidth(2, 196)
        for index in range(3, self.table.columnCount()):
            heading = self.table.horizontalHeaderItem(index).text()
            self.table.setColumnWidth(
                index, max(80, min(180, self.table.fontMetrics().horizontalAdvance(heading) + 24))
            )
        self.table.scrollToTop()
        for index, (_, status, _, _, _) in enumerate(records):
            if status == "excluded":
                for column in range(self.table.columnCount()):
                    self.table.item(index, column).setBackground(QColor("#fbf1e8"))
        if records:
            self.range_label.setText(
                f"{self.offset + 1:,}–{self.offset + len(records):,} of {total:,} rows"
            )
        else:
            self.range_label.setText("No rows match this filter")
        self.previous.setEnabled(self.offset > 0)
        self.next.setEnabled(self.offset + self.PAGE_SIZE < total)
