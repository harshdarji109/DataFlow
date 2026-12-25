"""Real PostgreSQL connector test enabled only by an isolated QA server."""

import os
from decimal import Decimal

import psycopg
import pytest
from PySide6.QtWidgets import QMessageBox

from dataflow.engine.dataset import load_dataset
from dataflow.engine.workflow import Node
from dataflow.storage.connections import (
    Connection,
    ConnectionStore,
    connect,
    inspect_columns,
    inspect_tables,
)
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.main_window import MainWindow

pytestmark = pytest.mark.skipif(
    not os.getenv("DATAFLOW_QA_PG_PORT"), reason="Requires isolated PostgreSQL QA server"
)


def test_real_postgresql_roundtrip_and_desktop(qtbot, tmp_path, monkeypatch):
    password = os.environ["DATAFLOW_QA_PG_PASSWORD"]
    port = int(os.environ["DATAFLOW_QA_PG_PORT"])
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Real PostgreSQL QA", "", tmp_path / "p")
    profile = ConnectionStore(project).save(
        Connection("Live PostgreSQL", "PostgreSQL", "postgres", "127.0.0.1", port, "qauser")
    )
    store = ConnectionStore(project)
    with connect(profile, password, write=True) as db:
        db.execute('CREATE SCHEMA "audit schema"')
        db.execute(
            'CREATE TABLE "audit schema"."orders data" ("ID" TEXT PRIMARY KEY, "Name" TEXT, "Amount" NUMERIC(18,2), "Note" TEXT)'
        )
        db.execute(
            'INSERT INTO "audit schema"."orders data" VALUES (%s,%s,%s,%s),(%s,%s,%s,%s)',
            ("001", "Alice", Decimal("125.50"), None, "002", "Bob", Decimal("-5.25"), "quoted"),
        )
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), connect(profile, password) as db:
        db.execute('DELETE FROM "audit schema"."orders data"')
    assert ("audit schema", "orders data") in inspect_tables(profile, password)
    assert inspect_columns(profile, "audit schema", "orders data", password) == [
        ("ID", "text"),
        ("Name", "text"),
        ("Amount", "numeric"),
        ("Note", "text"),
    ]
    source, count = store.extract(profile, "audit schema", "orders data", password)
    assert count == 2
    assert sorted(r.values for r in load_dataset(source.path, source.options).rows) == [
        ("001", "Alice", "125.50", ""),
        ("002", "Bob", "-5.25", "quoted"),
    ]
    with connect(profile, password, write=True) as db:
        db.execute("""ALTER TABLE "audit schema"."orders data" ADD COLUMN "Region" TEXT DEFAULT 'North'""")
    updated, count = store.extract(
        profile, "audit schema", "orders data", password, refresh_source_id=source.source_id
    )
    assert updated.source_id == source.source_id and count == 2 and updated.columns[-1] == "Region"
    assert store.publish(profile, "audit schema", "published", updated, password) == 2
    assert store.publish(profile, "audit schema", "published", updated, password, append=True) == 2
    with connect(profile, password, write=True) as db:
        assert db.execute('SELECT count(*) FROM "audit schema".published').fetchone()[0] == 4
        db.execute(
            'CREATE TABLE "audit schema".constrained ("ID" TEXT PRIMARY KEY, "Name" TEXT, "Amount" TEXT, "Note" TEXT, "Region" TEXT)'
        )
        db.execute(
            "INSERT INTO \"audit schema\".constrained VALUES ('002','Existing','0','','North')"
        )
    with pytest.raises(ValueError):
        store.publish(profile, "audit schema", "constrained", updated, password, append=True)
    with connect(profile, password) as db:
        assert db.execute('SELECT count(*) FROM "audit schema".constrained').fetchone()[0] == 1

    version = WorkflowStore(project).save(
        "Real destination",
        [
            Node("src", "source", "Snapshot", params={"source_id": updated.source_id}),
            Node(
                "dest",
                "destination",
                "PostgreSQL output",
                ("src",),
                {
                    "connection_id": profile.connection_id,
                    "schema": "audit schema",
                    "table": "workflow output",
                    "append": False,
                },
            ),
        ],
    )
    run_id, _, outputs = WorkflowStore(project).run(
        version.version_id, passwords={profile.connection_id: password}
    )
    assert outputs["dest"]["publication"] == "completed"
    assert WorkflowStore(project).history()[0]["run_id"] == run_id

    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window._pages["schedules"].timer.stop()
    window.navigate("connections")
    page = window._pages["connections"]
    page.profiles.setCurrentIndex(1)
    page.password.setText(password)
    page.test.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)
    assert "Connection succeeded" in page.notice.text()
    page.tables.setCurrentText("audit schema.orders data")
    page.columns.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)
    assert page.table.rowCount() == 5
    page.refresh.setCurrentIndex(1)
    page.impact.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)
    assert "Could not" not in page.notice.text()
    page.refresh.setCurrentIndex(0)
    page.extract.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)
    assert "Registered 2 rows" in page.notice.text()
    page.refresh_sources()
    page.source.setCurrentIndex(page.source.findData(updated))
    if page.source.currentIndex() < 1:
        page.source.setCurrentIndex(1)
    page.schema.setText("audit schema")
    page.destination.setText("desktop output")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.publish.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)
    assert "Committed" in page.notice.text()
    page.publication_history.click()
    assert page.table.rowCount() >= 4
    assert password.encode() not in project.database_path.read_bytes()
