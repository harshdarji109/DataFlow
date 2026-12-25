import sqlite3
from datetime import UTC, datetime

import duckdb
import pytest

from dataflow.engine.dataset import load_dataset
from dataflow.engine.pipeline import PipelineCancelled, Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.scheduler import execute_due
from dataflow.engine.workflow import Node, evaluate
from dataflow.storage.connections import (
    Connection,
    ConnectionStore,
    inspect_columns,
    inspect_tables,
)
from dataflow.storage.lineage import _descriptor, resolve_origins
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.workflows import WorkflowStore


@pytest.fixture
def setup(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Workflow test", "", tmp_path / "p")
    sources = SourceStore(project)
    left = project.workspace / "a.csv"
    right = project.workspace / "b.csv"
    left.write_text("ID,Name\n1, Alice \n2,Bob\n3,Carol\n3,Duplicate\n", encoding="utf-8")
    right.write_text("ID,City\n1,Pune\n2,Delhi\n3,Surat\n", encoding="utf-8")
    a = sources.save(left, ReadOptions(), fingerprint(left), ("ID", "Name"))
    b = sources.save(right, ReadOptions(), fingerprint(right), ("ID", "City"))
    return catalog, project, a, b


def graph(a, b):
    step = Step(
        "trim", "transformation", {"mode": "text", "columns": ["Name"], "operation": "trim"}
    )
    return [
        Node("a", "source", "Customers", params={"source_id": a.source_id}),
        Node("b", "source", "Locations", params={"source_id": b.source_id}),
        Node("r", "rule", "Trim", ("a",), {"step": step.to_dict()}),
        Node(
            "j",
            "join",
            "Join",
            ("r", "b"),
            {"left_keys": ["ID"], "right_keys": ["ID"], "mode": "inner"},
        ),
        Node("o", "output", "Matched customers", ("j",)),
        Node("o2", "output", "Clean names", ("r",)),
    ]


def test_workflow_versions_outputs_lineage_and_schedule(setup):
    _, project, a, b = setup
    store = WorkflowStore(project)
    version = store.save("Customers", graph(a, b))
    assert store.save("Customers", graph(a, b), version.workflow_id).version_no == 2
    run_id, preview, outputs = store.run(version.version_id)
    assert preview["r"].dataset.rows[0].values == ("1", "Alice")
    assert preview["j"].log["matched"] == 2
    assert len(preview["j"].log["issues"]) == 3
    assert outputs["o"]["rows"] == 2 and outputs["o2"]["rows"] == 4
    source = next(
        s for s in SourceStore(project).list_sources() if s.source_id == outputs["o"]["source_id"]
    )
    origins = resolve_origins(project, _descriptor(project, source), 1)
    assert {o.row for o in origins} == {1} and len(origins) == 2
    assert store.history()[0]["run_id"] == run_id
    ScheduleStore(project, workflow=True).save(version.version_id, datetime.now(UTC))
    assert execute_due(project)[0] == "completed"
    assert ScheduleStore(project, workflow=True).history()[0][1] == "completed"
    assert len(WorkflowStore(project).history()) == 2


def test_workflow_failure_and_cancel_leave_previous_output(setup):
    _, project, a, b = setup
    store = WorkflowStore(project)
    version = store.save("Customers", graph(a, b))
    _, _, outputs = store.run(version.version_id)
    path = project.workspace / outputs["o"]["path"]
    previous = fingerprint(path)
    with pytest.raises(PipelineCancelled):
        store.run(version.version_id, is_cancelled=lambda: True)
    assert store.history()[0]["status"] == "cancelled"
    a.path.write_text("ID,Name\n7,Changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Source changed"):
        store.run(version.version_id)
    assert store.history()[0]["status"] == "failed"
    assert fingerprint(path) == previous
    assert len(SourceStore(project).list_sources()) == 4


def test_graph_validation_and_append(setup):
    _, project, a, b = setup
    nodes = graph(a, b)
    with pytest.raises(ValueError, match="circular"):
        evaluate(
            project,
            [Node("a", "rule", "A", ("b",)), Node("b", "rule", "B", ("a",))],
            require_outputs=False,
        )
    with pytest.raises(ValueError, match="identical"):
        evaluate(
            project,
            [*nodes[:2], Node("app", "append", "Append", ("a", "b"))],
            require_outputs=False,
        )
    append = [
        nodes[0],
        Node("a2", "source", "A2", params={"source_id": a.source_id}),
        Node("app", "append", "Append", ("a", "a2")),
        Node("o", "output", "Output", ("app",)),
    ]
    result = evaluate(project, append)
    assert len(result["app"].dataset.rows) == 8
    assert result["app"].origins[5][0][1] == 1


def test_sqlite_snapshot_refresh_transaction_and_destination(setup, tmp_path):
    _, project, a, b = setup
    path = tmp_path / "live.sqlite"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "orders" (ID TEXT, Name TEXT)')
        db.executemany("INSERT INTO orders VALUES (?,?)", [("01", "One"), ("02", "Two")])
        db.execute("CREATE TABLE constrained (ID TEXT UNIQUE, Name TEXT)")
        db.execute("INSERT INTO constrained VALUES ('2','existing')")
    store = ConnectionStore(project)
    profile = store.save(Connection("Local", "SQLite", str(path)))
    assert ("main", "orders") in inspect_tables(profile)
    assert inspect_columns(profile, "main", "orders") == [("ID", "TEXT"), ("Name", "TEXT")]
    snapshot, count = store.extract(profile, "main", "orders")
    assert count == 2 and load_dataset(snapshot.path).rows[0].values == ("01", "One")
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE orders ADD COLUMN City TEXT")
    refreshed, _ = store.extract(profile, "main", "orders", refresh_source_id=snapshot.source_id)
    assert refreshed.columns == ("ID", "Name", "City") and snapshot.path.exists()
    from dataflow.storage.source_revisions import RevisionStore
    assert len(RevisionStore(project).list(snapshot.source_id)) == 2
    assert store.publish(profile, "main", "exported", a) == 4
    with pytest.raises(ValueError):
        store.publish(profile, "main", "constrained", a, append=True)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM constrained").fetchone()[0] == 1
    assert [p["status"] for p in store.publications()] == ["failed", "completed"]
    nodes = graph(a, b)
    nodes.append(
        Node(
            "dest",
            "destination",
            "DB destination",
            ("j",),
            {"connection_id": profile.connection_id, "schema": "main", "table": "matches"},
        )
    )
    version = WorkflowStore(project).save("Publish", nodes)
    _, _, outputs = WorkflowStore(project).run(version.version_id)
    assert outputs["dest"]["publication"] == "completed"
    assert WorkflowStore(project).history()[0]["status"] == "completed"
    _, _, outputs = WorkflowStore(project).run(version.version_id)
    assert outputs["dest"]["publication"] == "failed"
    assert WorkflowStore(project).history()[0]["status"] == "failed"


def test_duckdb_connector(setup, tmp_path):
    _, project, a, _ = setup
    path = tmp_path / "live.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE demo(ID VARCHAR, Name VARCHAR)")
        db.execute("INSERT INTO demo VALUES ('001','Test')")
    store = ConnectionStore(project)
    profile = store.save(Connection("Local warehouse", "DuckDB", str(path)))
    assert ("main", "demo") in inspect_tables(profile)
    snapshot, count = store.extract(profile, "main", "demo")
    assert count == 1 and load_dataset(snapshot.path).rows[0].values == ("001", "Test")
    assert store.publish(profile, "main", "new_table", a) == 4
    with duckdb.connect(str(path), read_only=True) as db:
        assert db.execute("SELECT count(*) FROM new_table").fetchone()[0] == 4


def test_workflow_ui_load_preview_save_and_run(qtbot, setup):
    from dataflow.ui.main_window import MainWindow

    catalog, project, a, b = setup
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.navigate("workflow")
    page = window._pages["workflow"]
    page.nodes = graph(a, b)
    page.name.setText("UI workflow")
    page._render()
    page.save.click()
    assert page.saved_version
    page.preview.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.results["j"].log["matched"] == 2
    page.run.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert WorkflowStore(project).history()[0]["status"] == "completed"
    window.navigate("connections")
    assert window._pages["connections"].source.count() >= 5


def test_schema_guard_includes_workflow(setup):
    from dataflow.engine.schema_guard import inspect_schema

    _, project, a, b = setup
    WorkflowStore(project).save("Customers", graph(a, b))
    path = project.workspace / "changed.csv"
    path.write_text("ID,FullName\n1,Alice\n", encoding="utf-8")
    report = inspect_schema(project, a, path)
    assert any("workflow" in i.name and i.compatibility == "Breaking" for i in report.impacts)


def test_postgres_failure_redacts_password(setup, monkeypatch):
    import psycopg

    from dataflow.storage import connections

    _, project, a, _ = setup
    store = ConnectionStore(project)
    profile = store.save(Connection("PG", "PostgreSQL", "test", user="tester"))
    secret = "test-private-credential"

    def disconnected(**kwargs):
        assert kwargs["password"] == secret
        raise psycopg.OperationalError("Connection lost: " + secret)

    monkeypatch.setattr(connections.psycopg, "connect", disconnected)
    with pytest.raises(ValueError, match="redacted"):
        store.publish(profile, "public", "result", a, secret)
    assert secret not in str(store.publications())
    assert secret not in str(store.list())
    assert secret.encode() not in project.database_path.read_bytes()


def test_database_ui_extract_and_publish(qtbot, setup, tmp_path, monkeypatch):
    from contextlib import closing

    from PySide6.QtWidgets import QMessageBox

    from dataflow.ui.main_window import MainWindow

    catalog, project, _, _ = setup
    path = tmp_path / "ui.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE demo(ID TEXT, Name TEXT)")
        db.execute("INSERT INTO demo VALUES ('01','One')")
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.navigate("connections")
    page = window._pages["connections"]
    page.name.setText("Local test")
    page.database.setText(str(path))
    page.save.click()
    assert page.profiles.currentData()
    page.test.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.tables.currentText() == "main.demo"
    page.columns.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.table.rowCount() == 2
    page.extract.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert ConnectionStore(project).extraction_history()[0]["row_count"] == 1
    page.refresh_sources()
    page.source.setCurrentIndex(1)
    page.destination.setText("published")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.publish.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert ConnectionStore(project).publications()[0]["status"] == "completed"
    page.publication_history.click()
    assert page.table.rowCount() == 1
