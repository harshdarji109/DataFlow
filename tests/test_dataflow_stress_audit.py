"""One hundred records, fifteen columns, five input formats and a realistic cleaning pipeline."""

import csv
import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import duckdb
from openpyxl import Workbook
from PySide6.QtWidgets import QFileDialog

from dataflow.engine.dataset import load_dataset
from dataflow.engine.lineage import trace_run
from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.engine.sql_workspace import query_datasets, run_query
from dataflow.reports.exporters import export_run
from dataflow.reports.quality_report import export_quality
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow

HEADERS = (
    "Order ID",
    "Customer ID",
    "Product",
    "Quantity",
    "Unit price",
    "Region",
    "Order Date",
    "Email",
    "Status",
    "Discount",
    "Channel",
    "Warehouse",
    "Postal code",
    "Notes",
    "Total",
)


def records():
    result = []
    for i in range(1, 101):
        qty = i % 5 + 1
        row = [
            f"{i:04d}",
            f"C{i:04d}",
            "Mouse",
            str(qty),
            "12.50",
            "North",
            "2026-01-01",
            f"user{i}@example.com",
            "Open",
            "0",
            "Online",
            "W01",
            "001234",
            "Sample",
            str(Decimal(qty) * Decimal("12.50")),
        ]
        if i == 1:
            row[5] = ""
        if i == 2:
            row[3] = "bad"
        if i == 3:
            row[3] = "0"
        if i == 4:
            row[6] = "not-a-date"
        if i == 5:
            row[7] = "broken"
        if i == 6:
            row[14] = "999"
        if i == 7:
            row[2] = " mouse "
        if i == 8:
            row[0] = "0009"
        if i == 10:
            row[3] = "1000"
            row[14] = "12500.00"
        result.append(row)
    result[-1] = list(result[4])
    return result


def fixture_files(tmp_path, rows):
    files = {}
    path = tmp_path / "audit.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADERS)
        writer.writerows(rows)
    files["csv"] = path
    path = tmp_path / "audit.xlsx"
    book = Workbook()
    book.active.title = "Orders"
    book.active.append(HEADERS)
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    files["xlsx"] = path
    path = tmp_path / "audit.json"
    path.write_text(
        json.dumps([dict(zip(HEADERS, row, strict=True)) for row in rows]), encoding="utf-8"
    )
    files["json"] = path
    columns = ",".join(f'"{name}" VARCHAR' for name in HEADERS)
    placeholders = ",".join("?" for _ in HEADERS)
    path = tmp_path / "audit.parquet"
    with duckdb.connect() as db:
        db.execute(f"CREATE TABLE records ({columns})")
        db.executemany(f"INSERT INTO records VALUES ({placeholders})", rows)
        db.execute(f"COPY records TO '{path.as_posix()}' (FORMAT PARQUET)")
    files["parquet"] = path
    path = tmp_path / "audit.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"CREATE TABLE records ({columns})")
        db.executemany(f"INSERT INTO records VALUES ({placeholders})", rows)
    files["sqlite"] = path
    return files


def test_import_five_formats_and_full_pipeline(qtbot, tmp_path, monkeypatch):
    rows = records()
    files = fixture_files(tmp_path, rows)
    hashes = {kind: fingerprint(path) for kind, path in files.items()}
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("100 row audit", "", tmp_path / "projects")
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window._pages["schedules"].timer.stop()
    window.navigate("import")
    page = window._pages["import"]
    sources = {}
    for kind, path in files.items():
        page.sources.setCurrentIndex(0)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, p=path: (str(p), ""))
        page.browse.click()
        if kind in ("xlsx", "sqlite"):
            page.load_sheets.click()
            qtbot.waitUntil(lambda: not page.busy, timeout=20000)
            page.sheet.setCurrentText("Orders" if kind == "xlsx" else "records")
        page.preview_button.click()
        qtbot.waitUntil(lambda: not page.busy, timeout=20000)
        assert page.table.rowCount() == 100 and page.table.columnCount() == 15, (
            kind,
            page.notice.text(),
        )
        page.save_button.click()
        qtbot.waitUntil(lambda: not page.busy, timeout=20000)
        sources[kind] = next(
            s for s in SourceStore(project).list_sources() if s.source_id == page.source_id
        )
        data = load_dataset(sources[kind].path, sources[kind].options)
        assert (
            data.columns == HEADERS and len(data.rows) == 100 and data.rows[0].values[0] == "0001"
        )
    source = sources["xlsx"]
    steps = [
        Step("duplicate", "duplicates", {"columns": ["Order ID"], "key_conflicts": "exclude"}),
        Step(
            "region",
            "missing_values",
            {"columns": ["Region"], "action": "replace", "value": "Unknown"},
        ),
        Step(
            "quantity",
            "validation",
            {"column": "Quantity", "check": "type", "type": "Integer", "required": True},
        ),
        Step(
            "positive",
            "validation",
            {"column": "Quantity", "check": "range", "min": "1", "required": True},
        ),
        Step(
            "date",
            "validation",
            {"column": "Order Date", "check": "date", "date_format": "%Y-%m-%d", "required": True},
        ),
        Step(
            "email",
            "validation",
            {
                "column": "Email",
                "check": "regex",
                "pattern": r"[^@]+@[^@]+\.[^@]+",
                "on_failure": "flag",
            },
        ),
        Step(
            "total",
            "validation",
            {
                "column": "Total",
                "check": "product",
                "left": "Quantity",
                "right": "Unit price",
                "on_failure": "flag",
            },
        ),
        Step("outlier", "outliers", {"column": "Quantity", "method": "iqr"}),
        Step(
            "text",
            "transformation",
            {
                "mode": "text",
                "columns": ["Product"],
                "operation": "map",
                "mapping": {"mouse": "Mouse"},
            },
        ),
        Step("cast", "transformation", {"mode": "cast", "column": "Quantity", "type": "Integer"}),
        Step(
            "revenue",
            "transformation",
            {
                "mode": "derive",
                "new_column": "Revenue paise",
                "left": "Quantity",
                "right": "Unit price",
                "operator": "multiply",
                "factor": "100",
                "type": "Integer",
            },
        ),
    ]
    version = PipelineStore(project).save("100 row cleaning audit", source.source_id, steps)
    run = execute(project, version.version_id)
    assert (run.status, run.input_count, run.accepted, run.excluded, run.flagged) == (
        "completed",
        100,
        95,
        5,
        3,
    ), run.error
    store = AnalyticsStore(project)
    result = store.clean(run.run_id)
    expected = sum(
        int(row[3]) * 1250 for i, row in enumerate(rows, 1) if i not in (2, 3, 4, 9, 100)
    )
    assert sum(row[-1] for row in result) == expected
    assert result[0][5] == "Unknown"
    assert {row[2] for row in result} == {"Mouse"}
    dataset = next(d for d in query_datasets(project) if d.identifier == run.run_id)
    query = run_query(
        project, (dataset.key,), f'SELECT SUM("Revenue paise"), COUNT(*) FROM "{dataset.alias}"'
    )
    assert query.rows[0] == (expected, 95)
    trace = trace_run(project, run.run_id, 1)
    assert trace.row == 1 and trace.origins[0].row == 1 and trace.changes
    for extension in ("csv", "xlsx", "parquet"):
        exported = export_run(store, run.run_id, tmp_path / f"clean.{extension}")
        options = ReadOptions(sheet="DataFlow") if extension == "xlsx" else ReadOptions()
        result_data = load_dataset(exported, options)
        assert len(result_data.rows) == 95 and len(result_data.columns) == 16
    assert (
        export_quality(store, run.run_id, tmp_path / "quality.pdf").read_bytes().startswith(b"%PDF")
    )
    assert all(fingerprint(path) == hashes[kind] for kind, path in files.items())


def test_large_scale_streaming_export_and_csv_formula_injection(tmp_path):
    """5,500-row streaming CSV/XLSX export (>4096 batch size) + CSV formula neutralization."""
    source_path = tmp_path / "large_formula.csv"
    payloads = [
        "=1+1",
        "+cmd|'/c calc'!A0",
        "-cmd|'/c calc'!A0",
        "@SUM(1,2)",
        "\t=2+2",
        "\r=3+3",
    ]
    negatives = ["-5.25", "-100", "-1e-5"]
    with source_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Order ID", "Note", "Amount"])
        for idx in range(1, 5501):
            note = payloads[idx - 1] if idx <= len(payloads) else f"row-{idx}"
            amount = negatives[idx - 1] if idx <= len(negatives) else str(Decimal(idx) / Decimal(4))
            writer.writerow([f"{idx:05d}", note, amount])

    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Large scale", "", tmp_path / "projects")
    source = SourceStore(project).save(
        source_path, ReadOptions(), fingerprint(source_path), ("Order ID", "Note", "Amount")
    )
    version = PipelineStore(project).save(
        "Streaming export check",
        source.source_id,
        [Step("noop_trim", "transformation", {"mode": "text", "columns": ["Order ID"], "operation": "trim"})],
    )
    run = execute(project, version.version_id)
    assert (run.status, run.accepted, run.excluded) == ("completed", 5500, 0), run.error

    store = AnalyticsStore(project)
    csv_out = export_run(store, run.run_id, tmp_path / "export_5500.csv")
    xlsx_out = export_run(store, run.run_id, tmp_path / "export_5500.xlsx")

    with csv_out.open(encoding="utf-8-sig", newline="") as stream:
        exported_rows = list(csv.reader(stream))
    assert exported_rows[0] == ["Order ID", "Note", "Amount"]
    assert len(exported_rows) == 5501
    for i, raw_payload in enumerate(payloads, 1):
        assert exported_rows[i][1] == "'" + raw_payload
    for i, literal in enumerate(negatives, 1):
        assert exported_rows[i][2] == literal

    xlsx_data = load_dataset(xlsx_out, ReadOptions(sheet="DataFlow"))
    assert len(xlsx_data.rows) == 5500
    assert xlsx_data.rows[0].values[1] == "=1+1"
    assert xlsx_data.rows[0].values[2] == "-5.25"
    assert xlsx_data.rows[-1].values[0] == "05500"

