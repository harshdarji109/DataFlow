"""Phase 5 analytics and report acceptance against actual run snapshots."""

from dataclasses import replace
from decimal import Decimal

import pytest

from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.reports.dashboard_report import export_dashboard
from dataflow.reports.quality_report import export_quality
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.dashboards import Dashboard, DashboardStore, calculate, drilldown, newer_run
from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore


@pytest.fixture
def sample(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Analytics", "", tmp_path / "projects")
    path = project.workspace / "data.csv"
    path.write_text(
        "ID,Region,Category,Date,Value\n1,North,A,2026-01-01,10.50\n2,North,A,2026-01-02,-5.25\n3,North,B,2026-01-03,99\n4,South,A,2026-01-01,30\n5,North,A,2026-02-01,12\n6,North,A,2026-01-02,bad\n",
        encoding="utf-8",
    )
    source = SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), ("ID", "Region", "Category", "Date", "Value")
    )
    step = Step(
        "trim", "transformation", {"mode": "text", "columns": ["Region"], "operation": "trim"}
    )
    pipeline = PipelineStore(project).save("Demo", source.source_id, [step])
    run = execute(project, pipeline.version_id)
    assert run.status == "completed"
    return catalog, project, source, pipeline, run


def test_multiple_filters_decimal_date_and_persist(sample):
    _, project, source, pipeline, run = sample
    config = Dashboard(
        "Filtered",
        run.run_id,
        group="Region",
        measure="Value",
        operation="sum",
        chart="column",
        filters=(("Region", "North"), ("Category", "A")),
        date_column="Date",
        date_from="2026-01-01",
        date_to="2026-01-31",
    )
    result = calculate(project, config)
    assert (result.matched, result.skipped, result.aggregate) == (3, 1, Decimal("5.25"))
    from dataflow.engine.sql_workspace import query_datasets, run_query

    dataset = next(t for t in query_datasets(project) if t.identifier == run.run_id)
    value = run_query(
        project,
        (dataset.key,),
        f"""SELECT SUM(TRY_CAST("Value" AS DECIMAL(18,2))) FROM "{dataset.alias}" WHERE "Region"='North' AND "Category"='A' AND "Date" BETWEEN '2026-01-01' AND '2026-01-31'""",
    ).rows[0][0]
    assert result.aggregate == value
    assert drilldown(project, config, group_index=0, result=result, limit=2)[2] == 3
    saved = DashboardStore(project).save(config)
    reopened = ProjectStore.read_project(project.database_path)
    assert calculate(reopened, DashboardStore(reopened).list()[0]) == result
    newer = execute(project, pipeline.version_id)
    assert newer_run(project, saved).target_id == newer.run_id
    assert (
        calculate(project, replace(config, target_id=source.source_id, target_type="source"))
        == result
    )
    assert calculate(project, replace(config, filters=(("Region", "missing"),))).matched == 0


def test_distribution_and_negative(sample):
    _, project, _, _, run = sample
    config = Dashboard("Distribution", run.run_id, measure="Value", chart="distribution")
    result = calculate(project, config)
    assert result.matched == 6 and result.skipped == 1 and sum(v for _, v in result.groups) == 5
    assert (
        sum(
            drilldown(project, config, group_index=i, result=result)[2]
            for i in range(len(result.groups))
        )
        == 5
    )
    empty = calculate(project, replace(config, filters=(("Region", "Unknown"),)))
    assert empty.aggregate == 0 and not empty.groups


def test_pdf_html_comparison_and_dashboard(qapp, sample, tmp_path):
    _, project, source, pipeline, run = sample
    newer = execute(project, pipeline.version_id)
    store = AnalyticsStore(project)
    config = Dashboard(
        "Filtered",
        newer.run_id,
        group="Region",
        measure="Value",
        operation="sum",
        chart="line",
        filters=(("Region", "North"),),
    )
    html = export_quality(
        store,
        newer.run_id,
        tmp_path / "quality.html",
        comparison_run_id=run.run_id,
        dashboard=config,
    )
    assert "Run comparison" in html.read_text(
        encoding="utf-8"
    ) and "data:image/png;base64" in html.read_text(encoding="utf-8")
    pdf = export_quality(
        store,
        newer.run_id,
        tmp_path / "quality.pdf",
        comparison_run_id=run.run_id,
        dashboard=config,
    )
    assert pdf.read_bytes().startswith(b"%PDF") and pdf.stat().st_size > 5000
    assert export_dashboard(project, config, tmp_path / "dash.pdf").read_bytes().startswith(b"%PDF")
    csv = export_dashboard(project, config, tmp_path / "dash.csv")
    assert "Region = North" in csv.read_text(encoding="utf-8-sig")
    with pytest.raises(ProjectError):
        export_quality(store, newer.run_id, source.path, overwrite=True)


def test_analytics_ui(qtbot, sample, monkeypatch):
    from dataflow.ui.main_window import MainWindow

    catalog, project, _, _, run = sample
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.navigate("dashboard", run.run_id)
    page = window._pages["dashboard"]
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    page.group.setCurrentText("Region")
    page.measure.setCurrentText("Value")
    page.operation.setCurrentText("sum")
    page.chart_kind.setCurrentText("column")
    page.filter_column.setCurrentText("Region")
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    page.filter_value.setCurrentText("North")
    page.add_filter.click()
    page.date_column.setCurrentText("Date")
    page.date_from.setText("2026-01-01")
    page.date_to.setText("2026-01-31")
    page.apply.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert Decimal(page.metrics[1].text()) == Decimal("104.25")
    page.dashboard_name.setText("North January")
    page.save_dashboard.click()
    assert DashboardStore(project).list()[0].filters == (("Region", "North"),)
    page.drill_all.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.drill_table.rowCount() == 4
    page.new_dashboard.click()
    page.saved.setCurrentIndex(1)
    page.load_dashboard.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.date_to.text() == "2026-01-31"
    from PySide6.QtWidgets import QFileDialog

    chart_path = project.workspace / "ui-dashboard.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(chart_path), "PDF"))
    page.export_dashboard.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert chart_path.read_bytes().startswith(b"%PDF")
    window.navigate("reports", run.run_id)
    reports = window._pages["reports"]
    reports.kind.setCurrentText("Quality report")
    reports.format.setCurrentText("PDF")
    reports.dashboard.setCurrentIndex(1)
    destination = project.workspace / "ui-quality.pdf"
    reports.export_to(destination, "quality")
    qtbot.waitUntil(lambda: not reports.busy, timeout=10000)
    assert destination.read_bytes().startswith(b"%PDF")
