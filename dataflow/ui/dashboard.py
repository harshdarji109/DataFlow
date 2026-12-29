"""Completed-run analytics: configurable measure, group, exact filters and interactive bars."""

from decimal import localcontext
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox

from dataflow.reports.dashboard_report import (
    finalize_dashboard_export,
    prepare_dashboard_export,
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
from dataflow.ui.dashboard_panels import (
    BarChart,
    build_chart_panel,
    build_controls_panel,
    build_dataset_panel,
    build_drill_section,
    build_metrics_panel,
    build_results_panel,
)
from dataflow.ui.data_widgets import DataPage, fill_table
from dataflow.ui.pages import PAGES

__all__ = ["BarChart", "DashboardPage"]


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

        self.content.addWidget(build_dataset_panel(self))
        self.content.addWidget(build_metrics_panel(self))
        summary = QHBoxLayout()
        summary.setSpacing(16)
        summary.addWidget(build_chart_panel(self), 2)
        summary.addWidget(build_controls_panel(self), 1)
        self.content.addLayout(summary)
        self.content.addWidget(build_results_panel(self))
        build_drill_section(self)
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
            for _kind, identifier, title, _ in self.datasets:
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
        for value_label in self.metrics:
            value_label.setText("—")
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
            for column in self.columns:
                for widget in (self.group, self.measure, self.filter_column, self.date_column):
                    widget.addItem(column, column)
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
            lambda: prepare_dashboard_export(
                project, config, filename, overwrite=Path(filename).exists()
            ),
            lambda prepared: self.notice.setText(
                f"Dashboard exported to {finalize_dashboard_export(prepared)}"
            ),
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
        target = self._target()
        self.refresh_run.setEnabled(loaded and target is not None and target[0] == "run")
        self.add_filter.setEnabled(loaded and self.filter_column.currentData() is not None)
        self.clear_filters.setEnabled(loaded)
        available = loaded and self.last_result is not None
        self.drill.setEnabled(available and bool(self.groups))
        self.drill_all.setEnabled(available)
        self.export_dashboard.setEnabled(available)
        self.drill_previous.setEnabled(available and self.drill_offset > 0)
        self.drill_next.setEnabled(available and self.drill_offset + 100 < self.drill_total)
