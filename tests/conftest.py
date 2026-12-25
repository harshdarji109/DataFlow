"""Reusable synthetic fixtures for the DataFlow expansion phases."""

import base64
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook

from dataflow.storage.metadata import ProjectStore


def write_workbook(path, columns, rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sales"
    sheet.append(columns)
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()
    return path


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)
    return path


@pytest.fixture
def phase0_sales_workbooks(tmp_path):
    """Three 100-row sales sheets plus a structurally incompatible revision."""
    columns = ("Order ID", "Customer ID", "Product", "Quantity", "Unit price", "Region")
    sales = {}
    for month, order, start in (
        ("jan", columns, 1),
        ("feb", ("Product", "Order ID", "Customer ID", "Region", "Unit price", "Quantity"), 101),
        ("mar", columns[:-1], 201),
    ):
        rows = []
        for number in range(start, start + 100):
            record = dict(zip(columns, (
                f"{number:04d}", f"{(number - 1) % 40 + 1:03d}",
                ("Mouse", "Keyboard", "USB Cable")[number % 3],
                number % 5 + 1, "12.50", ("North", "West")[number % 2],
            ), strict=True))
            rows.append(tuple(record[column] for column in order))
        sales[month] = write_workbook(tmp_path / f"{month}.xlsx", order, rows)
    changed_columns = ("Order ID", "Customer ID", "Product", "Units", "Region", "Discount %")
    sales["schema_changed"] = write_workbook(
        tmp_path / "schema_changed.xlsx", changed_columns,
        [("0001", "001", "Mouse", 2, "North", 10), ("0002", "002", "Keyboard", "two", "West", 0)],
    )
    return sales


@pytest.fixture
def phase0_dataset_revisions(tmp_path):
    """Two known keyed revisions and a third revision with an ambiguous key."""
    columns = ("Customer ID", "City", "Balance")
    old = [
        ("001", "Pune", "0.00"), ("002", "Delhi", "20.10"),
        ("003", "Surat", "30.00"), ("004", "Mumbai", "40.00"), ("005", "Pune", "50.00"),
    ]
    new = [
        ("001", "Pune", "0.00"), ("002", "Delhi", "25.10"),
        ("003", "Ahmedabad", "30.00"), ("004", "Mumbai", "45.00"),
        ("006", "Pune", "60.00"), ("007", "Surat", "70.00"),
    ]
    return {
        "old": write_csv(tmp_path / "revision_1.csv", columns, old),
        "new": write_csv(tmp_path / "revision_2.csv", columns, new),
        "duplicate": write_csv(
            tmp_path / "revision_conflict.csv", columns, [*new, ("003", "Delhi", "80.00")],
        ),
    }


@pytest.fixture
def phase0_join_inputs(tmp_path):
    left = write_csv(tmp_path / "orders.csv", ("Order ID", "Product"), [
        ("001", "Mouse"), ("002", "Keyboard"), ("003", "Mouse"),
        ("003", "USB Cable"), ("", "Keyboard"),
    ])
    right = write_csv(tmp_path / "details.csv", ("Order ID", "City"), [
        ("001", "Pune"), ("003", "Delhi"), ("004", "Surat"),
    ])
    return left, right


@pytest.fixture
def phase0_legacy_workspace(tmp_path):
    """Reconstruct an actual v0.27.0 workspace from frozen, portable data."""
    fixture_path = Path(__file__).parent / "fixtures" / "v027_workspace.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    workspace = tmp_path / "legacy"
    workspace.mkdir()
    source = fixture["source"]
    (workspace / source["name"]).write_bytes(base64.b64decode(source["bytes_base64"]))
    project_data = fixture["project"]
    database = workspace / "project.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("\n".join(project_data["dump"]))
        db.execute(f"PRAGMA application_id = {project_data['application_id']}")
        db.execute(f"PRAGMA user_version = {project_data['user_version']}")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.commit()
    with duckdb.connect(str(workspace / "analytics.duckdb")) as db:
        for table, data in fixture["analytics"].items():
            db.execute(data["schema"])
            if data["rows"]:
                placeholders = ",".join("?" for _ in data["rows"][0])
                db.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', data["rows"])
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.register_existing(database)
    return catalog, catalog.activate(project.project_id)
