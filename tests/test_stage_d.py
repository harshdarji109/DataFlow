"""Stage D persistence, run lifecycle, dashboard, export and desktop integration."""

import csv
from pathlib import Path
from threading import Event

import duckdb
import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QPushButton

from dataflow.engine.analysis import summarize
from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.reports.exporters import export_run
from dataflow.reports.quality_report import export_quality
from dataflow.storage import analytics
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow
from dataflow.ui.reports_page import ReportsPage
from dataflow.ui.run_review import RunReviewDialog
from dataflow.ui.step_dialog import StepDialog

SAMPLES = Path(__file__).parents[1] / "samples"


@pytest.fixture
def workspace(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Sales", "", tmp_path / "projects")
    path = tmp_path / "sales.csv"
    path.write_bytes((SAMPLES / "sales.csv").read_bytes())
    src = SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), load_dataset(path).columns
    )
    return catalog, project, src


def test_pipeline_versions_and_run_snapshots(workspace):
    _, project, src = workspace
    store = PipelineStore(project)
    first = store.save("Sales", src.source_id, sales_steps())
    second = store.save(
        "Sales revised", src.source_id, sales_steps(), pipeline_id=first.pipeline_id
    )
    assert (
        first.version_no == 1 and second.version_no == 2 and first.pipeline_id == second.pipeline_id
    )
    versions = PipelineStore(project).list_versions()
    assert {v.name for v in versions} == {"Sales", "Sales revised"}
    original = src.path.read_bytes()
    run = execute(project, first.version_id)
    repeat = execute(project, second.version_id)
    assert run.status == repeat.status == "completed" and run.run_id != repeat.run_id
    reopened = AnalyticsStore(project)
    assert (run.input_count, run.accepted, run.excluded, run.flagged) == (6, 4, 2, 0)
    assert reopened.clean(run.run_id) == reopened.clean(repeat.run_id)
    assert sum(r[-1] for r in reopened.clean(run.run_id)) == 430000
    assert [r[0] for r in reopened.review(run.run_id)] == [2, 5]
    assert len(reopened.logs(run.run_id)) == 6 and src.path.read_bytes() == original
    assert len(reopened.quality(run.run_id)) == len(run.columns)
    with reopened.connect() as db:
        assert db.execute(
            "SELECT count(*) FROM row_outcomes WHERE run_id=?", [run.run_id]
        ).fetchone() == (6,)


def test_overview_opens_latest_completed_run_for_excluded_row_review(qtbot, workspace, tmp_path):
    catalog, project, source = workspace
    catalog.activate(project.project_id)
    version = PipelineStore(project).save("Sales cleanup", source.source_id, sales_steps())
    run = execute(project, version.version_id)
    analytics = AnalyticsStore(project)
    analytics.fail(analytics.start(version, source), "failed", "Source changed.")
    window = MainWindow(catalog, tmp_path / "projects")
    qtbot.addWidget(window)
    window.show()
    overview = window._pages["overview"]
    assert overview.run.run_id == run.run_id
    assert [metric.text() for metric in overview.metrics] == ["6", "4", "2"]

    qtbot.mouseClick(overview.review, Qt.MouseButton.LeftButton)
    dialog = overview.findChild(RunReviewDialog)
    qtbot.waitUntil(dialog.isVisible)
    assert dialog.table.rowCount() == 2
    assert [dialog.table.item(i, 0).text() for i in range(2)] == ["2", "5"]
    assert all(dialog.table.item(i, 2).text() for i in range(2))
    assert dialog.table.item(1, 5).text() == "-1"

    qtbot.mouseClick(dialog.findChild(QPushButton, "review_accepted"), Qt.MouseButton.LeftButton)
    assert dialog.table.rowCount() == 4
    qtbot.mouseClick(dialog.findChild(QPushButton, "review_all"), Qt.MouseButton.LeftButton)
    assert dialog.table.rowCount() == 6
    dialog.close()
    assert window.current_page == "overview"

    columns, records = analytics.review_rows(run, status="excluded", limit=1, offset=1)
    assert columns == source.columns
    assert [record[0] for record in records] == [5]


def test_failed_cancelled_runs_do_not_replace_success(workspace):
    _, project, src = workspace
    v = PipelineStore(project).save("Sales", src.source_id, sales_steps())
    successful = execute(project, v.version_id)
    store = AnalyticsStore(project)
    previous = store.clean(successful.run_id)
    log = []
    cancelled = execute(project, v.version_id, is_cancelled=lambda: bool(log), on_step=log.append)
    assert cancelled.status == "cancelled" and len(store.logs(cancelled.run_id)) == 1
    src.path.write_text("bad,header\n1,2\n", encoding="utf-8")
    failed = execute(project, v.version_id)
    assert failed.status == "failed" and "changed" in failed.error
    assert store.clean(successful.run_id) == previous
    for run in (cancelled, failed):
        with pytest.raises(ProjectError):
            store.clean(run.run_id)


def test_cancel_publication_rolls_back_snapshot_and_audit(workspace, monkeypatch):
    _, project, source = workspace
    version = PipelineStore(project).save("Sales", source.source_id, sales_steps())
    previous = execute(project, version.version_id)
    store = AnalyticsStore(project)
    audit = store.review(previous.run_id)
    cancelled = Event()
    insert_rows = analytics._insert_rows
    stages = []

    def cancel_after_insert(*args):
        insert_rows(*args)
        cancelled.set()

    monkeypatch.setattr(analytics, "_insert_rows", cancel_after_insert)
    run = execute(
        project, version.version_id, is_cancelled=cancelled.is_set,
        on_publishing=lambda: stages.append("publishing"),
    )
    assert stages == ["publishing"]
    assert run.status == "cancelled" and "publishing" in run.error
    assert store.review(run.run_id) == []
    assert store.review(previous.run_id) == audit
    assert sum(row[-1] for row in store.clean(previous.run_id)) == 430000
    with store.connect() as db:
        assert db.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name=?",
            [f"clean_{run.run_id}"],
        ).fetchone() is None
        assert not db.execute(
            "SELECT 1 FROM row_outcomes WHERE run_id=?", [run.run_id]
        ).fetchall()


def test_parquet_conflict_is_reported_before_file_picker(workspace, qtbot, monkeypatch, tmp_path):
    _, project, _ = workspace
    path = tmp_path / "conflicts.csv"
    path.write_text("ID,id\n001,A\n", encoding="utf-8")
    source = SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), load_dataset(path).columns
    )
    version = PipelineStore(project).save("Conflicts", source.source_id, [Step("dedupe", "duplicates")])
    run = execute(project, version.version_id)
    assert run.status == "completed", run.error
    page = ReportsPage()
    qtbot.addWidget(page)
    page.set_project(project)
    page.format.setCurrentText("Parquet")
    assert "ID" in page.format_notice.text() and "id" in page.format_notice.text()
    assert not page.export.isEnabled()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: pytest.fail("Unexpected picker"))
    page._export()
    target = tmp_path / "conflicts.parquet"
    with pytest.raises(ProjectError, match="conflicts"):
        export_run(AnalyticsStore(project), run.run_id, target)
    assert not target.exists()
    page.format.setCurrentText("CSV")
    assert page.export.isEnabled() and not page.format_notice.text()


def test_dashboard_aggregation_and_filter(workspace):
    _, project, src = workspace
    v = PipelineStore(project).save("Sales", src.source_id, sales_steps())
    run = execute(project, v.version_id)
    store = AnalyticsStore(project)
    count, skipped, total, groups = summarize(
        run.columns,
        store.clean(run.run_id),
        group="Product",
        measure="Revenue paise",
        operation="sum",
    )
    assert (count, skipped, total) == (4, 0, 430000) and dict(groups) == {
        "Mouse": 250000,
        "Keyboard": 120000,
        "USB Cable": 60000,
    }
    count, skipped, total, _ = summarize(
        run.columns,
        store.clean(run.run_id),
        measure="Quantity",
        operation="sum",
        filter_column="Product",
        filter_value="Mouse",
    )
    assert (count, skipped, total) == (2, 0, 5)


def test_exports_roundtrip_and_protection(workspace, tmp_path):
    _, project, src = workspace
    v = PipelineStore(project).save("Sales <demo>", src.source_id, sales_steps())
    run = execute(project, v.version_id)
    store = AnalyticsStore(project)
    for suffix in ("csv", "xlsx", "parquet"):
        clean = export_run(store, run.run_id, tmp_path / f"clean.{suffix}")
        review = export_run(store, run.run_id, tmp_path / f"review.{suffix}", kind="review")
        assert clean.is_file() and review.is_file()
        if suffix == "csv":
            with clean.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            assert (
                len(rows) == 5
                and rows[0][-1] == "Revenue paise"
                and sum(int(row[-1]) for row in rows[1:]) == 430000
            )
        elif suffix == "xlsx":
            book = load_workbook(clean, read_only=True)
            rows = list(book.active.values)
            book.close()
            assert len(rows) == 5 and sum(row[-1] for row in rows[1:]) == 430000
        else:
            with duckdb.connect() as db:
                assert db.execute(
                    'SELECT count(*),sum("Revenue paise") FROM read_parquet(?)', [str(clean)]
                ).fetchone() == (4, 430000)
                assert db.execute(
                    "SELECT count(*) FROM read_parquet(?)", [str(review)]
                ).fetchone() == (2,)
    report = export_quality(store, run.run_id, tmp_path / "quality.html")
    text = report.read_text(encoding="utf-8")
    assert "Sales &lt;demo&gt;" in text and "Step log" in text and "duplicate" in text
    with pytest.raises(ProjectError, match="already exists"):
        export_run(store, run.run_id, tmp_path / "clean.csv")
    with pytest.raises(ProjectError, match="original input"):
        export_run(store, run.run_id, src.path, overwrite=True)


def test_step_form_creates_rule(qtbot):
    dialog = StepDialog(("Order ID", "Quantity"))
    qtbot.addWidget(dialog)
    dialog.kind.setCurrentText("Numeric range")
    dialog.widgets["column"][1].setCurrentText("Quantity")
    dialog.widgets["min"][1].setText("1")
    dialog._accept()
    assert (
        dialog.result_step.params["min"] == "1"
        and dialog.result_step.params["column"] == "Quantity"
    )


def test_desktop_end_to_end(qtbot, workspace, tmp_path):
    catalog, _project, _ = workspace
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.navigate("pipelines")
    page = window._pages["pipelines"]
    page.name.setText("Sales demo")
    qtbot.mouseClick(page.load_template, Qt.MouseButton.LeftButton)
    assert page.table.rowCount() == 6 and page.save.isEnabled()
    qtbot.mouseClick(page.preview, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.before.rowCount() == 6 and page.after.rowCount() == 4
    qtbot.mouseClick(page.save, Qt.MouseButton.LeftButton)
    assert page.version and page.run.isEnabled()
    qtbot.mouseClick(page.run, Qt.MouseButton.LeftButton)
    history = window._pages["history"]
    qtbot.waitUntil(lambda: not history.busy, timeout=20000)
    assert (
        history.clean_table.rowCount() == 4
        and history.review_table.rowCount() == 2
        and "Completed" in history.summary.text()
    )
    assert history.review_filter.count() == 3
    history.review_filter.setCurrentIndex(1)
    assert history.review_table.rowCount() == 1
    history.review_filter.setCurrentIndex(0)
    qtbot.mouseClick(history.dashboard, Qt.MouseButton.LeftButton)
    dash = window._pages["dashboard"]
    qtbot.waitUntil(lambda: not dash.busy, timeout=10000)
    dash.group.setCurrentText("Product")
    dash.operation.setCurrentText("sum")
    dash.measure.setCurrentText("Revenue paise")
    qtbot.mouseClick(dash.apply, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not dash.busy, timeout=10000)
    assert dash.metrics[1].text() == "430000" and dash.table.rowCount() == 3
    window.navigate("reports")
    report = window._pages["reports"]
    report.export_to(tmp_path / "export.csv", "clean")
    qtbot.waitUntil(lambda: not report.busy, timeout=10000)
    assert (tmp_path / "export.csv").is_file()
    window.close()
    reopened = MainWindow(ProjectStore(catalog.catalog_path), tmp_path)
    qtbot.addWidget(reopened)
    reopened.show()
    reopened.navigate("history")
    assert reopened._pages["history"].clean_table.rowCount() == 4

def test_column_picker_uses_readable_theme(qtbot):
    from PySide6.QtGui import QPalette

    from dataflow.ui.theme import STYLESHEET

    dialog = StepDialog(["Order ID", "Quantity"])
    qtbot.addWidget(dialog)
    dialog.setStyleSheet(STYLESHEET)
    dialog.show()
    picker = dialog.widgets["columns"][1]
    palette = picker.palette()
    assert palette.color(QPalette.ColorRole.Base).name() == "#ffffff"
    assert palette.color(QPalette.ColorRole.Text).name() == "#203437"
    assert palette.color(QPalette.ColorRole.Highlight).name() == "#d3ebe4"
    assert palette.color(QPalette.ColorRole.HighlightedText).name() == "#143e37"


def test_step_dialog_surfaces_are_readable_with_dark_palette(qtbot):
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QDialogButtonBox, QLabel

    from dataflow.ui.theme import STYLESHEET

    dialog = StepDialog(("Order ID", "Quantity"))
    qtbot.addWidget(dialog)
    dark = QPalette()
    dark.setColor(QPalette.ColorRole.Window, QColor("#222222"))
    dark.setColor(QPalette.ColorRole.Button, QColor("#222222"))
    dark.setColor(QPalette.ColorRole.Base, QColor("#222222"))
    dialog.setPalette(dark)
    dialog.setStyleSheet(STYLESHEET)
    dialog.show()
    heading = dialog.findChild(QLabel, "sectionHeading")
    buttons = dialog.findChild(QDialogButtonBox)
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    assert dialog.palette().color(QPalette.ColorRole.Window).name() == "#f3f6f6"
    assert heading.palette().color(QPalette.ColorRole.WindowText).name() == "#1b3538"
    assert cancel.palette().color(QPalette.ColorRole.Button).name() == "#ffffff"
    assert cancel.palette().color(QPalette.ColorRole.ButtonText).name() == "#244743"
