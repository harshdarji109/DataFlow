"""Reusable chart widget and panel builders for the Analytics Studio dashboard page."""

from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from dataflow.reports.chart_render import paint_chart
from dataflow.ui.data_widgets import data_table
from dataflow.ui.pages import card, fields, label, make_button
from dataflow.ui.theme import CHART_PALETTE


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
        try:
            self.regions = paint_chart(
                painter,
                self.rect(),
                self.kind,
                self.values,
                palette=CHART_PALETTE,
                return_regions=True,
                empty_text="No numeric groups to display",
            )
        finally:
            painter.end()

    def mouseMoveEvent(self, event):
        for rect, name, value in self.regions:
            if rect.contains(event.position()):
                QToolTip.showText(event.globalPosition().toPoint(), f"{name}: {value}", self)
                return
        QToolTip.hideText()


def build_dataset_panel(page):
    """Create the dataset/saved-dashboard selection card and attach controls to ``page``."""
    panel = card()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(20, 20, 20, 20)
    page.selection = QComboBox()
    page.selection.setObjectName("dashboardRun")
    layout.addLayout(fields(("Completed run or registered source", page.selection)))
    page.saved = QComboBox()
    page.dashboard_name = QLineEdit()
    page.dashboard_name.setPlaceholderText("Dashboard name")
    layout.addLayout(fields(("Saved dashboard", page.saved), ("Name", page.dashboard_name)))
    row = QHBoxLayout()
    page.save_dashboard = make_button("Save dashboard", "saveDashboard", page._save_dashboard)
    page.load_dashboard = make_button("Open", "openDashboard", page._open_dashboard)
    page.new_dashboard = make_button("New", "newDashboard", page._new_dashboard)
    page.delete_dashboard = make_button("Delete", "deleteDashboard", page._delete_dashboard)
    page.refresh_run = make_button(
        "Latest successful run", "refreshDashboardRun", page._refresh_run
    )
    for button in (
        page.save_dashboard,
        page.load_dashboard,
        page.new_dashboard,
        page.delete_dashboard,
        page.refresh_run,
    ):
        row.addWidget(button)
    layout.addLayout(row)
    layout.addWidget(page.notice)
    return panel


def build_controls_panel(page):
    """Create the dashboard analysis settings card and attach controls to ``page``."""
    controls = card()
    settings = QVBoxLayout(controls)
    settings.setContentsMargins(16, 16, 16, 16)
    settings.addWidget(label("Analysis settings", "sectionHeading"))
    page.group = QComboBox()
    page.group.setObjectName("groupColumn")
    page.measure = QComboBox()
    page.measure.setObjectName("measureColumn")
    page.operation = QComboBox()
    page.operation.addItems(["count", "sum", "average", "min", "max"])
    page.operation.setObjectName("aggregation")
    page.filter_column = QComboBox()
    page.filter_value = QComboBox()
    page.filter_column.setObjectName("filterColumn")
    page.filter_value.setObjectName("filterValue")
    for name, widget in [
        ("Group by", page.group),
        ("Measure", page.measure),
        ("Operation", page.operation),
        ("Filter column", page.filter_column),
        ("Filter value", page.filter_value),
    ]:
        settings.addLayout(fields((name, widget)))
    page.chart_kind = QComboBox()
    page.chart_kind.addItems(("bar", "column", "line", "distribution"))
    settings.addLayout(fields(("Chart type", page.chart_kind)))
    page.add_filter = make_button("Add exact filter", "addDashboardFilter", page._add_filter)
    page.clear_filters = make_button(
        "Clear added filters", "clearDashboardFilters", page._clear_filters
    )
    page.filter_summary = label("", "cardText", True)
    settings.addWidget(page.add_filter)
    settings.addWidget(page.clear_filters)
    settings.addWidget(page.filter_summary)
    page.date_column = QComboBox()
    page.date_from = QLineEdit()
    page.date_to = QLineEdit()
    page.date_from.setPlaceholderText("YYYY-MM-DD")
    page.date_to.setPlaceholderText("YYYY-MM-DD")
    settings.addLayout(fields(("Date column", page.date_column)))
    settings.addLayout(
        fields(("From (inclusive)", page.date_from), ("To (inclusive)", page.date_to))
    )
    page.apply = make_button(
        "Update dashboard", "updateDashboard", page._calculate, primary=True
    )
    settings.addWidget(page.apply)
    settings.addStretch()
    return controls


def build_metrics_panel(page):
    """Create the summary KPI strip card and attach ``page.metrics``."""
    metrics = card()
    layout = QHBoxLayout(metrics)
    layout.setContentsMargins(20, 20, 20, 20)
    page.metrics = []
    for title in ("Rows matching filter", "Aggregate value", "Skipped nonnumeric"):
        col = QVBoxLayout()
        col.addWidget(label(title, "cardText", True))
        value = label("—", "projectHeading", True)
        col.addWidget(value)
        layout.addLayout(col, 1)
        page.metrics.append(value)
    return metrics


def build_chart_panel(page):
    """Create the chart card and attach ``page.chart_title`` and ``page.chart``."""
    graph = card()
    layout = QVBoxLayout(graph)
    layout.setContentsMargins(20, 20, 20, 20)
    page.chart_title = label("Top 10 groups", "sectionHeading")
    layout.addWidget(page.chart_title)
    page.chart = BarChart()
    layout.addWidget(page.chart)
    return graph


def build_results_panel(page):
    """Create the grouped results table card with pagination controls."""
    details = card()
    layout = QVBoxLayout(details)
    layout.setContentsMargins(20, 20, 20, 20)
    layout.addWidget(label("Grouped results", "sectionHeading"))
    page.table = data_table("dashboardTable", 220)
    layout.addWidget(page.table)
    paging = QHBoxLayout()
    page.previous = make_button("Previous", "previousDashboardPage", lambda: page._show_page(-1))
    page.next = make_button("Next", "nextDashboardPage", lambda: page._show_page(1))
    page.page_label = label("", "cardText")
    paging.addWidget(page.previous)
    paging.addWidget(page.page_label)
    paging.addWidget(page.next)
    paging.addStretch()
    layout.addLayout(paging)
    return details


def build_drill_section(page):
    """Attach drilldown action buttons, table, and pagination onto ``page.content``."""
    page.drill = make_button(
        "Inspect selected group", "dashboardDrill", lambda: page._drill(True)
    )
    page.drill_all = make_button(
        "Inspect all filtered rows", "dashboardDrillAll", lambda: page._drill(False)
    )
    page.export_dashboard = make_button("Export dashboard", "exportDashboard", page._export)
    row = QHBoxLayout()
    for button in (page.drill, page.drill_all, page.export_dashboard):
        row.addWidget(button)
    page.content.addLayout(row)
    page.drill_table = data_table("dashboardDrillTable", 220)
    page.content.addWidget(page.drill_table)
    page.drill_summary = label("", "cardText")
    paging = QHBoxLayout()
    page.drill_previous = make_button(
        "Previous rows", "previousDrill", lambda: page._drill_page(-100)
    )
    page.drill_next = make_button("Next rows", "nextDrill", lambda: page._drill_page(100))
    for widget in (page.drill_previous, page.drill_summary, page.drill_next):
        paging.addWidget(widget)
    page.content.addLayout(paging)
