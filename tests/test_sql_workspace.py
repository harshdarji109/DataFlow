"""Isolated SQL execution, history and safe query exports."""

import pytest
from openpyxl import load_workbook

from dataflow.engine.bulk_import import inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.engine.sql_workspace import (
    QueryCancelled,
    QueryError,
    execute_query,
    query_datasets,
    run_query,
)
from dataflow.reports.exporters import export_query
from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.storage.queries import QueryStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


@pytest.fixture
def prepared(phase0_legacy_workspace, tmp_path):
    catalog, project = phase0_legacy_workspace
    path = tmp_path / "customers.csv"
    path.write_text("ID,City\n001,Pune\n002,Delhi\n", encoding="utf-8")
    source = SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), preview_dataset(path).columns
    )
    items = query_datasets(project)
    customers = next(item for item in items if item.identifier == source.source_id)
    sales = next(item for item in items if item.kind == "run")
    return catalog, project, path, customers, sales


def test_sql_queries_history_and_exports(prepared, tmp_path):
    catalog, project, path, customers, sales = prepared
    sql = f'SELECT SUM("Revenue paise") AS total FROM "{sales.alias}"'
    result = execute_query(project, (sales.key,), sql)
    assert result.columns == ("total",) and result.rows[0][0] == 430000
    query = f'SELECT ID, City, total FROM "{customers.alias}" CROSS JOIN ({sql}) ORDER BY ID'
    result = execute_query(project, (customers.key, sales.key), query)
    assert [row[:2] for row in result.rows] == [("001", "Pune"), ("002", "Delhi")]
    QueryStore(project).save("My report", query, (customers.key, sales.key))
    reopened = ProjectStore(catalog.catalog_path).active_project()
    saved = QueryStore(reopened).list()
    assert saved[0].name == "My report" and len(saved) == 3
    for ext in ("csv", "xlsx", "parquet"):
        destination = tmp_path / f"query.{ext}"
        export_query(project, result, destination)
        assert preview_dataset(destination).rows[0][:2] == ("001", "Pune")
    with pytest.raises(ProjectError, match="input"):
        export_query(project, result, path, overwrite=True)
    workbook = load_workbook(tmp_path / "query.xlsx", read_only=True)
    try:
        assert workbook.active["A2"].value == "001"
    finally:
        workbook.close()


@pytest.mark.parametrize(
    "query",
    [
        "CREATE TABLE sample (id INT)",
        "SELECT 1; DROP TABLE sample",
        "ATTACH ':memory:' AS other",
        "COPY (SELECT 1) TO 'output.csv'",
        "SELECT * FROM read_text('C:/Windows/win.ini')",
        "SELECT * FROM glob('*')",
    ],
)
def test_sql_rejects_unsafe_operations(prepared, query):
    _, project, _, _, _ = prepared
    with pytest.raises(QueryError):
        run_query(project, (), query)


def test_sql_query_bounds_and_cancel(prepared):
    _, project, _, customers, _ = prepared
    result = run_query(project, (), "SELECT * FROM range(11000)")
    assert len(result.rows) == 10000 and result.truncated
    with pytest.raises(QueryCancelled):
        run_query(project, (customers.key,), "SELECT 1", cancel=lambda: True)
    with pytest.raises(QueryError, match="time limit"):
        run_query(project, (), "SELECT 1", timeout=0)
    with pytest.raises(QueryError, match="time limit"):
        run_query(
            project, (), "SELECT SUM(sin(i::DOUBLE)) FROM range(1000000000) t(i)", timeout=0.1
        )


def test_sql_protects_unregistered_bulk_inputs_and_external_reads(prepared, tmp_path):
    _, project, _, _, _ = prepared
    raw = tmp_path / "raw.csv"
    raw.write_text("ID,Value\n001,7\n", encoding="utf-8")
    digest = fingerprint(raw)
    publish_bulk(project, plan_bulk(inspect_bulk([(raw, ReadOptions())])))
    result = run_query(project, (), "SELECT 1 AS value")
    with pytest.raises(ProjectError, match="bulk input"):
        export_query(project, result, raw, overwrite=True)
    with pytest.raises(QueryError, match="disabled"):
        run_query(project, (), f"SELECT * FROM read_text('{raw.as_posix()}')")
    assert fingerprint(raw) == digest


def test_sql_desktop(prepared, qtbot):
    catalog, _, _, customers, _ = prepared
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("sql")
    page = window._pages["sql"]
    index = next(i for i, item in enumerate(page.datasets) if item.key == customers.key)
    page.tables.setCurrentRow(index)
    page.insert.click()
    page.run.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.result and page.table.rowCount() == 2
    assert page.table.item(0, 0).text() == "001"
    page.save_query("Customers")
    assert page.history.count() >= 3
    page.editor.setPlainText("SELECT * FROM range(250)")
    page.run.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.table.rowCount() == 100 and page.next.isEnabled()
    page.next.click()
    assert page.table.item(0, 0).text() == "100"
