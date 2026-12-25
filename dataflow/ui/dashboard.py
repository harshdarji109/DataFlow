"""Completed-run analytics: configurable measure, group, exact filters and interactive bars."""

from decimal import localcontext

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from dataflow.storage.dashboards import (
    Dashboard,
    DashboardStore,
    calculate,
    distinct,
    drilldown,
    newer_run,
    targets,
)
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class BarChart(QWidget):
    """Native chart, showing the highest groups (hover a bar for its precise value)."""

    def __init__(self):
        super().__init__()
        self.values = []
        self.regions = []
        self.kind = "bar"
        self.setMinimumSize(260, 280)
        self.setMouseTracking(True)

    def set_values(self, values, kind="bar"):
        self.kind = kind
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
        if self.kind != "bar":
            self._vertical(painter, data)
            return
        max_abs = max(abs(v) for _, v in data) or 1
        top = 8
        height = min(36, (self.height() - 16) / len(data))
        left = min(180, self.width() * 0.30)
        right = self.width() - 96
        zero = left + (right - left) / 2 if any(v < 0 for _, v in data) else left
        extent = min(zero - left, right - zero) if zero > left else right - left
        painter.setPen(QColor("#dce4ed"))
        painter.drawLine(QLineF(zero, top, zero, top + height * len(data)))
        for i, (name, value) in enumerate(data):
            y = top + i * height
            painter.setPen(QColor("#18283a"))
            painter.drawText(
                QRectF(0, y, left - 8, height),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(left - 12)),
            )
            width = float(value / max_abs) * extent
            if value:
                rect = QRectF(min(zero, zero + width), y + (height - 12) / 2, abs(width), 12)
                painter.fillRect(rect, QColor("#007867") if value > 0 else QColor("#8194a9"))
                self.regions.append((rect, name, value))
            painter.setPen(QPen(QColor("#52637a")))
            painter.drawText(
                QRectF(right + 8, y, 88, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(str(value), Qt.TextElideMode.ElideRight, 82),
            )

    def _vertical(self, painter, data):
        left, right = 20, max(40, self.width() - 20)
        top, bottom = 20, self.height() - 55
        low = min(0, min(v for _, v in data))
        high = max(0, max(v for _, v in data))
        span = high - low or 1
        zero = bottom - float((0 - low) / span) * (bottom - top)
        width = (right - left) / len(data)
        painter.setPen(QColor("#9eafbc"))
        painter.drawLine(QLineF(left, zero, right, zero))
        previous = None
        for i, (name, value) in enumerate(data):
            x = left + (i + 0.5) * width
            y = bottom - float((value - low) / span) * (bottom - top)
            if self.kind == "line":
                point = QPointF(x, y)
                painter.setPen(QPen(QColor("#007867"), 2))
                if previous is not None:
                    painter.drawLine(QLineF(previous, point))
                painter.setBrush(QColor("#007867"))
                painter.drawEllipse(point, 4, 4)
                previous = point
                region = QRectF(x - 8, y - 8, 16, 16)
            else:
                region = QRectF(x - width * 0.32, min(y, zero), width * 0.64, max(2, abs(y - zero)))
                painter.fillRect(region, QColor("#007867") if value >= 0 else QColor("#8194a9"))
            self.regions.append((region, name, value))
            painter.setPen(QColor("#52637a"))
            painter.drawText(
                QRectF(x - width / 2, bottom + 8, width, 38),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                painter.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, max(12, int(width - 5))
                ),
            )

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
        self.datasets = []
        self.saved_id = ""
        self.extra_filters = []
        self.last_config = None
        self.last_result = None
        self.drill_index = None
        self.drill_offset = 0
        self.drill_total = 0
        self.groups = []
        self.page_index = 0
        self.group_heading = "Count"
        self.columns = ()
        self.loading = False
        panel = card()
        l = QVBoxLayout(panel)
        l.setContentsMargins(20, 20, 20, 20)
        self.selection = QComboBox()
        self.selection.setObjectName("dashboardRun")
        l.addLayout(fields(("Completed run or registered source", self.selection)))
        self.saved = QComboBox()
        self.dashboard_name = QLineEdit()
        self.dashboard_name.setPlaceholderText("Dashboard name")
        l.addLayout(fields(("Saved dashboard", self.saved), ("Name", self.dashboard_name)))
        row = QHBoxLayout()
        self.save_dashboard = make_button("Save dashboard", "saveDashboard", self._save_dashboard)
        self.load_dashboard = make_button("Open", "openDashboard", self._open_dashboard)
        self.new_dashboard = make_button("New", "newDashboard", self._new_dashboard)
        self.delete_dashboard = make_button("Delete", "deleteDashboard", self._delete_dashboard)
        self.refresh_run = make_button(
            "Latest successful run", "refreshDashboardRun", self._refresh_run
        )
        for button in (
            self.save_dashboard,
            self.load_dashboard,
            self.new_dashboard,
            self.delete_dashboard,
            self.refresh_run,
        ):
            row.addWidget(button)
        l.addLayout(row)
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
        self.chart_kind = QComboBox()
        self.chart_kind.addItems(("bar", "column", "line", "distribution"))
        settings.addLayout(fields(("Chart type", self.chart_kind)))
        self.add_filter = make_button("Add exact filter", "addDashboardFilter", self._add_filter)
        self.clear_filters = make_button(
            "Clear added filters", "clearDashboardFilters", self._clear_filters
        )
        self.filter_summary = label("", "cardText", True)
        settings.addWidget(self.add_filter)
        settings.addWidget(self.clear_filters)
        settings.addWidget(self.filter_summary)
        self.date_column = QComboBox()
        self.date_from = QLineEdit()
        self.date_to = QLineEdit()
        self.date_from.setPlaceholderText("YYYY-MM-DD")
        self.date_to.setPlaceholderText("YYYY-MM-DD")
        settings.addLayout(fields(("Date column", self.date_column)))
        settings.addLayout(
            fields(("From (inclusive)", self.date_from), ("To (inclusive)", self.date_to))
        )
        self.apply = make_button(
            "Update dashboard", "updateDashboard", self._calculate, primary=True
        )
        settings.addWidget(self.apply)
        settings.addStretch()
        l.addWidget(self.notice)
        self.content.addWidget(panel)
        metrics = card()
        ml = QHBoxLayout(metrics)
        ml.setContentsMargins(20, 20, 20, 20)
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
        gl.setContentsMargins(20, 20, 20, 20)
        self.chart_title = label("Top 10 groups", "sectionHeading")
        gl.addWidget(self.chart_title)
        self.chart = BarChart()
        gl.addWidget(self.chart)
        summary = QHBoxLayout()
        summary.setSpacing(16)
        summary.addWidget(graph, 2)
        summary.addWidget(controls, 1)
        self.content.addLayout(summary)
        details = card()
        dl = QVBoxLayout(details)
        dl.setContentsMargins(20, 20, 20, 20)
        dl.addWidget(label("Grouped results", "sectionHeading"))
        self.table = data_table("dashboardTable", 220)
        dl.addWidget(self.table)
        paging = QHBoxLayout()
        self.previous = make_button(
            "Previous", "previousDashboardPage", lambda: self._show_page(-1)
        )
        self.next = make_button("Next", "nextDashboardPage", lambda: self._show_page(1))
        self.page_label = label("", "cardText")
        paging.addWidget(self.previous)
        paging.addWidget(self.page_label)
        paging.addWidget(self.next)
        paging.addStretch()
        dl.addLayout(paging)
        self.content.addWidget(details)
        self.drill = make_button(
            "Inspect selected group", "dashboardDrill", lambda: self._drill(True)
        )
        self.drill_all = make_button(
            "Inspect all filtered rows", "dashboardDrillAll", lambda: self._drill(False)
        )
        self.export_dashboard = make_button("Export dashboard", "exportDashboard", self._export)
        row = QHBoxLayout()
        for button in (self.drill, self.drill_all, self.export_dashboard):
            row.addWidget(button)
        self.content.addLayout(row)
        self.drill_table = data_table("dashboardDrillTable", 220)
        self.content.addWidget(self.drill_table)
        self.drill_summary = label("", "cardText")
        row = QHBoxLayout()
        self.drill_previous = make_button(
            "Previous rows", "previousDrill", lambda: self._drill_page(-100)
        )
        self.drill_next = make_button("Next rows", "nextDrill", lambda: self._drill_page(100))
        for widget in (self.drill_previous, self.drill_summary, self.drill_next):
            row.addWidget(widget)
        self.content.addLayout(row)
        self.content.addStretch()
        self.selection.currentIndexChanged.connect(self._load)
        self.filter_column.currentIndexChanged.connect(self._filter_values)
        self.operation.currentIndexChanged.connect(self.update_controls)
        self.chart_kind.currentIndexChanged.connect(self.update_controls)
        self.saved.currentIndexChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.saved_id = ""
        self.dashboard_name.clear()
        self.refresh_sources(load=False)

    def refresh_sources(self, selected=None, *, load=True):
        if self.busy:
            return
        selected = selected or self.selection.currentData()
        self.loading = True
        self.selection.clear()
        self.selection.addItem("Select completed run", None)
        try:
            self.datasets = targets(self.project) if self.project else []
            for kind, identifier, title, _ in self.datasets:
                self.selection.addItem(title, identifier)
            self._refresh_saved()
            self.selection.setCurrentIndex(
                (max(0, self.selection.findData(selected)) or (1 if self.datasets else 0))
                if load
                else 0
            )
        except Exception as exc:  # noqa: BLE001 - UI error boundary
            self.notice.setText(str(exc))
        finally:
            self.loading = False
        self._load()

    def _load(self, *_, calculate_now=True):
        if self.loading:
            return
        self.groups = []
        self.page_index = 0
        self.columns = ()
        self.chart.set_values([])
        fill_table(self.table, (), ())
        for v in self.metrics:
            v.setText("—")
        item = next((t for t in self.datasets if t[1] == self.selection.currentData()), None)
        self.last_config = self.last_result = None
        self.drill_offset = self.drill_total = 0
        fill_table(self.drill_table, (), ())
        self.drill_summary.clear()
        self.extra_filters = []
        self.filter_summary.clear()
        self.date_from.clear()
        self.date_to.clear()
        self.loading = True
        for widget, title in (
            (self.group, "All rows"),
            (self.measure, "Select measure"),
            (self.filter_column, "No filter"),
            (self.date_column, "No date filter"),
        ):
            widget.clear()
            widget.addItem(title, None)
        self.filter_value.clear()
        if item:
            self.columns = item[3]
            for c in self.columns:
                for w in (self.group, self.measure, self.filter_column, self.date_column):
                    w.addItem(c, c)
        self.loading = False
        self.update_controls()
        if item and calculate_now:
            self._calculate()
        elif not item:
            self.notice.setText("Select a completed run or registered source.")

    def _target(self):
        return next((t for t in self.datasets if t[1] == self.selection.currentData()), None)

    def _config(self):
        item = self._target()
        if not item:
            raise ValueError("Choose a dataset.")
        filters = list(self.extra_filters)
        if self.filter_column.currentData() is not None and self.filter_value.count():
            value = self.filter_value.currentData()
            filters.append(
                (self.filter_column.currentData(), None if value is None else str(value))
            )
        return Dashboard(
            self.dashboard_name.text(),
            item[1],
            item[0],
            self.group.currentData(),
            self.measure.currentData(),
            self.operation.currentText(),
            self.chart_kind.currentText(),
            tuple(filters),
            self.date_column.currentData(),
            self.date_from.text().strip(),
            self.date_to.text().strip(),
            self.saved_id,
        )

    def _filter_values(self, *_):
        if self.loading:
            return
        self.filter_value.clear()
        column = self.filter_column.currentData()
        item = self._target()
        if column is not None and item is not None:
            config = Dashboard("", item[1], item[0])
            project = self.project

            def ready(values):
                for value in values:
                    self.filter_value.addItem("(null)" if value is None else str(value), value)

            self.run_task(
                lambda: distinct(project, config, column), ready, "Loading filter values..."
            )
        self.update_controls()

    def _add_filter(self):
        column = self.filter_column.currentData()
        if column is not None and self.filter_value.count():
            value = self.filter_value.currentData()
            self.extra_filters.append((column, None if value is None else str(value)))
            self.filter_column.setCurrentIndex(0)
            self._filter_text()

    def _clear_filters(self):
        self.extra_filters.clear()
        self.filter_column.setCurrentIndex(0)
        self._filter_text()

    def _filter_text(self):
        self.filter_summary.setText(
            " AND ".join(f"{c} = {v if v is not None else '(null)'}" for c, v in self.extra_filters)
        )

    def _calculate(self):
        if self.busy or not self._target():
            return
        config, project = self._config(), self.project

        def ready(result):
            self.last_config, self.last_result = config, result
            self.groups = list(result.groups)
            for widget, value in zip(
                self.metrics, (result.matched, result.aggregate, result.skipped), strict=True
            ):
                widget.setText("-" if value is None else str(value))
            self.page_index = 0
            self.group_heading = (
                "Count" if config.chart == "distribution" else config.operation.title()
            )
            self._show_page()
            self.chart.set_values(self.groups, config.chart)
            self.chart_title.setText(
                "Distribution" if config.chart == "distribution" else "First 10 groups"
            )
            self.drill_offset = self.drill_total = 0
            self.drill_summary.clear()
            fill_table(self.drill_table, (), ())
            self.notice.setText(
                f"{len(self.groups)} groups - {result.matched} matching rows - {result.skipped} nonnumeric"
            )
            if (
                result.aggregate is not None
                and config.operation != "count"
                and config.chart != "distribution"
                and str(config.measure).lower().endswith(" paise")
            ):
                with localcontext() as ctx:
                    ctx.prec = 700
                    self.notice.setText(
                        self.notice.text()
                        + f". Aggregate in paise; INR {result.aggregate / 100:,.2f} (display rounded)."
                    )

        self.run_task(lambda: calculate(project, config), ready, "Calculating dashboard...")

    def _refresh_saved(self):
        self.saved.blockSignals(True)
        self.saved.clear()
        self.saved.addItem("Choose dashboard", None)
        if self.project:
            for dashboard in DashboardStore(self.project).list():
                self.saved.addItem(dashboard.name, dashboard.dashboard_id)
        self.saved.setCurrentIndex(max(0, self.saved.findData(self.saved_id)))
        self.saved.blockSignals(False)

    def _save_dashboard(self):
        try:
            config = DashboardStore(self.project).save(self._config())
            self.saved_id = config.dashboard_id
            self._refresh_saved()
            self.notice.setText("Dashboard saved.")
        except (ValueError, RuntimeError) as exc:
            self.notice.setText(str(exc))

    def _apply_config(self, config):
        index = self.selection.findData(config.target_id)
        if index < 0:
            self.notice.setText("Saved dashboard data is unavailable.")
            return
        self.loading = True
        self.selection.setCurrentIndex(index)
        self.loading = False
        self._load(calculate_now=False)
        self.saved_id = config.dashboard_id
        self.dashboard_name.setText(config.name)
        for widget, value in (
            (self.group, config.group),
            (self.measure, config.measure),
            (self.date_column, config.date_column),
        ):
            widget.setCurrentIndex(max(0, widget.findData(value)))
        self.operation.setCurrentText(config.operation)
        self.chart_kind.setCurrentText(config.chart)
        self.extra_filters = list(config.filters)
        self._filter_text()
        self.date_from.setText(config.date_from)
        self.date_to.setText(config.date_to)
        self._calculate()

    def _open_dashboard(self):
        selected = self.saved.currentData()
        config = next(
            (d for d in DashboardStore(self.project).list() if d.dashboard_id == selected), None
        )
        if config:
            self._apply_config(config)

    def _new_dashboard(self):
        self.saved_id = ""
        self.dashboard_name.clear()
        self.saved.setCurrentIndex(0)
        self._clear_filters()

    def _delete_dashboard(self):
        selected = self.saved.currentData()
        if (
            selected
            and QMessageBox.question(
                self, "Delete dashboard", "Delete this saved dashboard definition?"
            )
            == QMessageBox.StandardButton.Yes
        ):
            DashboardStore(self.project).delete(selected)
            if selected == self.saved_id:
                self._new_dashboard()
            self._refresh_saved()
            self.update_controls()

    def _refresh_run(self):
        try:
            config = newer_run(self.project, self._config())
            self.datasets = targets(self.project)
            self.loading = True
            self.selection.clear()
            self.selection.addItem("Select completed run", None)
            for _, identifier, title, _ in self.datasets:
                self.selection.addItem(title, identifier)
            self.loading = False
            self._apply_config(config)
        except (ValueError, RuntimeError) as exc:
            self.notice.setText(str(exc))

    def _drill(self, selected):
        self.drill_index = (
            self.page_index * self.PAGE_SIZE + self.table.currentRow()
            if selected and self.table.currentRow() >= 0
            else None
        )
        self.drill_offset = 0
        self._drill_page(0)

    def _drill_page(self, delta):
        config, result, project = self.last_config, self.last_result, self.project
        if not config or not result:
            return
        offset = max(0, self.drill_offset + delta)
        group = self.drill_index

        def ready(data):
            columns, rows, total = data
            self.drill_offset, self.drill_total = offset, total
            fill_table(self.drill_table, columns, rows)
            self.drill_summary.setText(
                f"{offset + 1 if rows else 0}-{offset + len(rows)} of {total} rows"
            )

        self.run_task(
            lambda: drilldown(project, config, group_index=group, result=result, offset=offset),
            ready,
            "Loading matching records...",
        )

    def _export(self):
        from pathlib import Path

        from dataflow.reports.dashboard_report import export_dashboard

        if not self.last_config:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export dashboard",
            str(self.project.workspace / "dashboard.pdf"),
            "PDF (*.pdf);;HTML (*.html);;CSV (*.csv)",
        )
        if not filename:
            return
        config, project = self.last_config, self.project
        self.run_task(
            lambda: export_dashboard(project, config, filename, overwrite=Path(filename).exists()),
            lambda path: self.notice.setText(f"Dashboard exported to {path}"),
            "Exporting dashboard...",
        )

    def _show_page(self, direction=0):
        self.page_index += direction
        start = self.page_index * self.PAGE_SIZE
        page = self.groups[start : start + self.PAGE_SIZE]
        fill_table(
            self.table,
            ("Group", self.group_heading),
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
        for widget in (
            self.group,
            self.operation,
            self.filter_column,
            self.chart_kind,
            self.date_column,
            self.date_from,
            self.date_to,
        ):
            widget.setEnabled(loaded)
        self.measure.setEnabled(
            loaded
            and (
                self.operation.currentText() != "count"
                or self.chart_kind.currentText() == "distribution"
            )
        )
        self.filter_value.setEnabled(loaded and self.filter_column.currentData() is not None)
        self.apply.setEnabled(loaded)
        self.page_label.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.previous.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.next.setVisible(len(self.groups) > self.PAGE_SIZE)
        self.previous.setEnabled(loaded and self.page_index > 0)
        self.next.setEnabled(loaded and (self.page_index + 1) * self.PAGE_SIZE < len(self.groups))

        self.saved.setEnabled(enabled)
        self.dashboard_name.setEnabled(loaded)
        self.save_dashboard.setEnabled(loaded)
        self.load_dashboard.setEnabled(enabled and self.saved.currentData() is not None)
        self.delete_dashboard.setEnabled(enabled and self.saved.currentData() is not None)
        self.new_dashboard.setEnabled(loaded)
        self.refresh_run.setEnabled(loaded and self._target()[0] == "run")
        self.add_filter.setEnabled(loaded and self.filter_column.currentData() is not None)
        self.clear_filters.setEnabled(loaded)
        available = loaded and self.last_result is not None
        self.drill.setEnabled(available and bool(self.groups))
        self.drill_all.setEnabled(available)
        self.export_dashboard.setEnabled(available)
        self.drill_previous.setEnabled(available and self.drill_offset > 0)
        self.drill_next.setEnabled(available and self.drill_offset + 100 < self.drill_total)
