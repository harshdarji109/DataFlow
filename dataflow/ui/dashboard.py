"""Completed-run analytics: configurable measure, group, exact filters and interactive bars."""

from decimal import localcontext

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QToolTip, QVBoxLayout, QWidget

from dataflow.storage.analytics import AnalyticsStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label
from dataflow.ui.projects import _button


class BarChart(QWidget):
    """Native chart, showing the highest groups (hover a bar for its precise value)."""

    def __init__(self):
        super().__init__()
        self.values = []
        self.regions = []
        self.setMinimumHeight(260)
        self.setMouseTracking(True)

    def set_values(self, values):
        self.values = values[:10]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.regions = []
        data = [(str(k) if k is not None else "(null)", v) for k, v in self.values if v is not None]
        if not data:
            painter.setPen(QColor("#4d6465"))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "No numeric groups to display"
            )
            return
        max_abs = max(abs(v) for _, v in data) or 1
        top = 12
        height = max(20, (self.height() - 24) / len(data))
        left = min(180, self.width() * 0.30)
        right = self.width() - 90
        zero = left + (right - left) / 2 if any(v < 0 for _, v in data) else left
        extent = min(zero - left, right - zero) if zero > left else right - left
        painter.setPen(QPen(QColor("#cfdfda")))
        painter.drawLine(QRectF(zero, top, 1, height * len(data)).topLeft(),
                         QRectF(zero, top, 1, height * len(data)).bottomLeft())
        for i, (name, value) in enumerate(data):
            y = top + i * height
            painter.setPen(QColor("#17394a"))
            painter.drawText(
                QRectF(4, y, left - 9, height),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(left - 12)),
            )
            width = float(value / max_abs) * extent
            rect = QRectF(min(zero, zero + width), y + 5, max(1, abs(width)), max(8, height - 10))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#087563") if value >= 0 else QColor("#a66543"))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QPen(QColor("#17394a")))
            painter.drawText(
                QRectF(right + 5, y, 85, height),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(str(value), Qt.TextElideMode.ElideRight, 82),
            )
            self.regions.append((rect, name, value))

    def mouseMoveEvent(self, event):
        for rect, name, value in self.regions:
            if rect.contains(event.position()):
                QToolTip.showText(event.globalPosition().toPoint(), f"{name}: {value}", self)
                return
        QToolTip.hideText()


class DashboardPage(DataPage):
    PAGE_SIZE = 100

    def __init__(self, navigate):
        super().__init__(PAGES["dashboard"])
        self.runs = []
        self.groups = []
        self.page_index = 0
        self.group_heading = "Count"
        self.columns = ()
        self.loading = False
        panel = card()
        l = QVBoxLayout(panel)
        l.setContentsMargins(18, 18, 18, 18)
        self.selection = QComboBox()
        self.selection.setObjectName("dashboardRun")
        l.addLayout(fields(("Completed run", self.selection)))
        controls = card()
        settings = QVBoxLayout(controls)
        settings.setContentsMargins(16, 16, 16, 16)
        settings.addWidget(label("Analysis settings", "sectionHeading"))
        self.group = QComboBox()
        self.group.setObjectName("groupColumn")
        self.measure = QComboBox()
        self.measure.setObjectName("measureColumn")
        self.operation = QComboBox()
        self.operation.addItems(["count", "sum", "average", "min", "max"])
        self.operation.setObjectName("aggregation")
        self.filter_column = QComboBox()
        self.filter_value = QComboBox()
        self.filter_column.setObjectName("filterColumn")
        self.filter_value.setObjectName("filterValue")
        for name, w in [
            ("Group by", self.group),
            ("Measure", self.measure),
            ("Operation", self.operation),
            ("Filter column", self.filter_column),
            ("Filter value", self.filter_value),
        ]:
            settings.addLayout(fields((name, w)))
        self.apply = _button("Update dashboard", "updateDashboard", self._calculate, primary=True)
        settings.addWidget(self.apply)
        settings.addStretch()
        l.addWidget(self.notice)
        self.content.addWidget(panel)
        metrics = card()
        ml = QHBoxLayout(metrics)
        ml.setContentsMargins(18, 18, 18, 18)
        self.metrics = []
        for title in ("Rows matching filter", "Aggregate value", "Skipped nonnumeric"):
            col = QVBoxLayout()
            col.addWidget(label(title, "cardText", True))
            value = label("—", "projectHeading", True)
            col.addWidget(value)
            ml.addLayout(col, 1)
            self.metrics.append(value)
        self.content.addWidget(metrics)
        graph = card()
        gl = QVBoxLayout(graph)
        gl.setContentsMargins(18, 18, 18, 18)
        gl.addWidget(label("Top groups (up to 10)", "sectionHeading"))
        self.chart = BarChart()
        gl.addWidget(self.chart)
        summary = QHBoxLayout()
        summary.setSpacing(16)
        summary.addWidget(graph, 2)
        summary.addWidget(controls, 1)
        self.content.addLayout(summary)
        details = card()
        dl = QVBoxLayout(details)
        dl.setContentsMargins(18, 18, 18, 18)
        dl.addWidget(label("Grouped results", "sectionHeading"))
        self.table = data_table("dashboardTable", 220)
        dl.addWidget(self.table)
        paging = QHBoxLayout()
        self.previous = _button("Previous", "previousDashboardPage", lambda: self._show_page(-1))
        self.next = _button("Next", "nextDashboardPage", lambda: self._show_page(1))
        self.page_label = label("", "cardText")
        paging.addWidget(self.previous)
        paging.addWidget(self.page_label)
        paging.addWidget(self.next)
        paging.addStretch()
        dl.addLayout(paging)
        self.content.addWidget(details)
        self.content.addStretch()
        self.selection.currentIndexChanged.connect(self._load)
        self.filter_column.currentIndexChanged.connect(self._filter_values)
        self.operation.currentIndexChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.refresh_sources(load=False)

    def refresh_sources(self, selected=None, *, load=True):
        if self.busy:
            return
        selected = selected or self.selection.currentData()
        self.loading = True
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
                (max(0, self.selection.findData(selected)) or (1 if self.runs else 0))
                if load
                else 0
            )
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._load()

    def _load(self, *_):
        if self.loading:
            return
        self.groups = []
        self.page_index = 0
        self.columns = ()
        self.chart.set_values([])
        fill_table(self.table, (), ())
        for v in self.metrics:
            v.setText("—")
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        self.loading = True
        for widget, title in (
            (self.group, "All rows"),
            (self.measure, "Select measure"),
            (self.filter_column, "No filter"),
        ):
            widget.clear()
            widget.addItem(title, None)
        self.filter_value.clear()
        if run:
            self.columns = run.columns
            for c in self.columns:
                for w in (self.group, self.measure, self.filter_column):
                    w.addItem(c, c)
        self.loading = False
        self.update_controls()
        if run:
            self._calculate()
        else:
            self.notice.setText("Complete a pipeline run to analyze data.")

    def _filter_values(self, *_):
        if self.loading:
            return
        self.filter_value.clear()
        column = self.filter_column.currentData()
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        if column is not None and run is not None:
            store = AnalyticsStore(self.project)

            def ready(values):
                for value in values:
                    self.filter_value.addItem("(null)" if value is None else str(value), value)

            self.run_task(
                lambda: store.distinct_values(run, column), ready, "Loading filter values…"
            )
        self.update_controls()

    def _calculate(self):
        run = next((r for r in self.runs if r.run_id == self.selection.currentData()), None)
        if run is None or self.busy:
            return
        store = AnalyticsStore(self.project)
        group, measure = self.group.currentData(), self.measure.currentData()
        operation = self.operation.currentText()
        filter_column, filter_value = self.filter_column.currentData(), self.filter_value.currentData()

        def ready(result):
            count, skipped, total, self.groups = result
            for widget, value in zip(self.metrics, (count, total, skipped), strict=True):
                widget.setText("—" if value is None else str(value))
            self.page_index = 0
            self.group_heading = operation.title()
            self._show_page()
            self.chart.set_values(self.groups)
            self.notice.setText(
                f"{len(self.groups)} groups · {count} matching rows · {skipped} skipped for numeric aggregation"
            )
            if (
                total is not None
                and operation != "count"
                and str(measure).lower().endswith(" paise")
            ):
                with localcontext() as ctx:
                    ctx.prec = 700
                    self.notice.setText(
                        self.notice.text()
                        + f". Aggregate in paise; INR {total / 100:,.2f} (display rounded)."
                    )
        self.run_task(
            lambda: store.summarize(
                run, group=group, measure=measure, operation=operation,
                filter_column=filter_column, filter_value=filter_value,
            ),
            ready,
            "Calculating dashboard…",
        )

    def _show_page(self, direction=0):
        self.page_index += direction
        start = self.page_index * self.PAGE_SIZE
        page = self.groups[start:start + self.PAGE_SIZE]
        fill_table(
            self.table, ("Group", self.group_heading),
            [("(null)" if k is None else k, "—" if v is None else v) for k, v in page],
        )
        self.page_label.setText(
            f"{start + 1}–{start + len(page)} of {len(self.groups)}" if page else ""
        )
        self.update_controls()

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        self.selection.setEnabled(enabled)
        loaded = enabled and bool(self.columns)
        for widget in (self.group, self.operation, self.filter_column):
            widget.setEnabled(loaded)
        self.measure.setEnabled(loaded and self.operation.currentText() != "count")
        self.filter_value.setEnabled(loaded and self.filter_column.currentData() is not None)
        self.apply.setEnabled(loaded)
        self.page_label.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.previous.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.next.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.previous.setEnabled(loaded and self.page_index > 0)
        self.next.setEnabled(loaded and (self.page_index + 1) * self.PAGE_SIZE < len(self.groups))
