"""Stage E reader, join, graph and scheduling integration tests."""

import json
import sqlite3
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt

from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.extra_readers import list_tables
from dataflow.engine.joins import join_datasets, join_sources, save_join
from dataflow.engine.pipeline import Step
from dataflow.engine.profiling import profile_dataset
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.engine.scheduler import execute_due
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.graph_editor import GraphEditor
from dataflow.ui.main_window import MainWindow

SAMPLES = Path(__file__).parents[1] / "samples"


@pytest.fixture
def workspace(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Sales", "", tmp_path / "projects")
    paths = []
    for name in ("sales.csv", "order_details.json"):
        path = tmp_path / name
        path.write_bytes((SAMPLES / name).read_bytes())
        paths.append(path)
    sources = [
        SourceStore(project).save(p, ReadOptions(), fingerprint(p), load_dataset(p).columns)
        for p in paths
    ]
    return catalog, project, sources


def test_json_flat_and_invalid(tmp_path):
    path = tmp_path / "input.json"
    path.write_text('[{"id":"001","amount":12.345},{"id":"002","grade":null}]', encoding="utf-8")
    result = preview_dataset(path)
    assert result.columns == ("id", "amount", "grade")
    assert result.rows == (("001", "12.345", ""), ("002", "", ""))
    for invalid in ('{"id":1}', '[{"x":[]}]', '[{"x":1,"x":2}]', '[{"x":NaN}]'):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ReaderError):
            preview_dataset(path)


def test_parquet_reader(tmp_path):
    path = tmp_path / "input.parquet"
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE sample AS SELECT '001' AS id, 12.34::DECIMAL(8,2) AS amount, NULL::VARCHAR AS blank"
        )
        db.execute("COPY sample TO ? (FORMAT PARQUET)", [str(path)])
    before = fingerprint(path)
    assert preview_dataset(path).rows == (("001", "12.34", ""),)
    assert fingerprint(path) == before
    assert profile_dataset(path).row_count == 1


def test_sqlite_read_only_table_and_journal(tmp_path):
    path = tmp_path / "input.sqlite"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "odd "" name" (id TEXT, value INTEGER)')
        db.execute('INSERT INTO "odd "" name" VALUES (?,?)', ("001", 5))
        db.execute("CREATE VIEW view1 AS SELECT 1")
    before = fingerprint(path)
    assert list_tables(path) == ('odd " name',)
    assert preview_dataset(path, ReadOptions(table='odd " name')).rows == (("001", "5"),)
    assert fingerprint(path) == before
    with pytest.raises(ReaderError):
        preview_dataset(path, ReadOptions(table="view1"))
    Path(str(path) + "-wal").write_bytes(b"pending")
    with pytest.raises(ReaderError, match="WAL"):
        preview_dataset(path, ReadOptions(table='odd " name'))


def test_join_modes_and_conflicts():
    left = Dataset.from_rows(
        ("id", "value"), [("001", "L"), ("002", "L2"), ("003", "L3"), ("003", "L4"), ("", "blank")]
    )
    right = Dataset.from_rows(("key", "value"), [("001", "R"), ("003", "R3"), ("004", "R4")])
    for mode, count in (("inner", 1), ("left", 3), ("right", 2), ("full", 4)):
        result = join_datasets(left, right, ["id"], ["key"], mode)
        assert result.matched == 1 and len(result.dataset.rows) == count
        assert result.dataset.columns[-2:] == ("Left source row", "Right source row")
        assert result.dataset.rows[0].values == ("001", "L", "001", "R", "1", "1")
        assert {issue.reason for issue in result.issues} == {
            "missing key",
            "unmatched key",
            "ambiguous duplicate key",
        }
        assert sum(i.reason == "ambiguous duplicate key" for i in result.issues) == 3
    with pytest.raises(ValueError):
        join_datasets(left, right, ["bad"], ["key"])


def test_join_saved_and_audited(workspace):
    _, project, (left, right) = workspace
    result = join_sources(left, right, ["Order ID"], ["Order ID"], "full")
    assert result.matched == 3 and len(result.dataset.rows) == 5
    source, manifest = save_join(project, result, left, right, ["Order ID"], ["Order ID"], "full")
    assert source.source_id in {s.source_id for s in SourceStore(project).list_sources()}
    assert len(load_dataset(source.path).rows) == 5
    audit = json.loads(manifest.read_text(encoding="utf-8"))
    assert audit["matched"] == 3 and len(audit["issues"]) == 5
    assert (
        fingerprint(left.path) == left.fingerprint and fingerprint(right.path) == right.fingerprint
    )
    right.path.write_text('[{"Order ID":"changed"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        save_join(project, result, left, right, ["Order ID"], ["Order ID"], "full")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy path limit")
def test_deep_workspace_join_and_snapshot(workspace):
    catalog, project, (left, right) = workspace
    root = project.workspace.parent
    suffix = Path("x") / "Nested-00000000" / "joins" / ("join-" + "0" * 32 + ".json")
    padding = 278 - len(str(root / suffix))
    assert padding >= 0, "Run the test with a shorter pytest base directory."
    nested = catalog.create_project("Nested", "", root / ("x" * (padding + 1)))
    sources = SourceStore(nested)
    left, right = [
        sources.save(s.path, s.options, s.fingerprint, s.columns) for s in (left, right)
    ]
    keys = ["Order ID"]
    result = join_sources(left, right, keys, keys, "full")
    source, manifest = save_join(nested, result, left, right, keys, keys, "full")
    assert source.path.is_file() and manifest.is_file()
    assert len(str(manifest)) < 260
    version = PipelineStore(nested).save("Joined data", source.source_id, [Step("dedupe", "duplicates")])
    run = execute(nested, version.version_id)
    assert run.status == "completed", run.error
    assert len(AnalyticsStore(nested).clean(run.run_id)) == 5

    too_deep = replace(nested, workspace=nested.workspace / ("y" * 30))
    with pytest.raises(ValueError, match="Move the workspace to a shorter path"):
        save_join(too_deep, result, left, right, keys, keys, "full")
    assert not too_deep.workspace.exists()


def test_graph_drag_connect_cycle_and_persistence(qtbot, workspace):
    _, project, (source, _) = workspace
    steps = sales_steps()
    editor = GraphEditor(source.columns, steps)
    qtbot.addWidget(editor)
    editor.show()
    qtbot.waitUntil(editor.isVisible)
    editor.canvas.fit_graph()
    first, second = steps[0].step_id, steps[1].step_id
    # Remove and recreate a dependency with the actual port drag interaction.
    editor.start.setCurrentIndex(editor.start.findData(first))
    editor.end.setCurrentIndex(editor.end.findData(second))
    editor._disconnect()
    a = editor.canvas.mapFromScene(editor.nodes[first].scenePos() + QPointF(174, 38))
    b = editor.canvas.mapFromScene(editor.nodes[second].scenePos() + QPointF(15, 38))
    qtbot.mousePress(editor.canvas.viewport(), Qt.MouseButton.LeftButton, pos=a)
    qtbot.mouseRelease(editor.canvas.viewport(), Qt.MouseButton.LeftButton, pos=b)
    assert first in next(s.depends_on for s in editor.steps if s.step_id == second)
    assert not editor.connect_nodes(second, first)
    assert "Circular" in editor.notice.text()
    start_position = editor.nodes[first].scenePos()
    start = editor.canvas.mapFromScene(start_position + QPointF(60, 20))
    qtbot.mousePress(editor.canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(editor.canvas.viewport(), pos=start + QPoint(25, 35))
    qtbot.mouseRelease(
        editor.canvas.viewport(), Qt.MouseButton.LeftButton, pos=start + QPoint(25, 35)
    )
    assert editor.nodes[first].scenePos() != start_position
    position = editor.current_positions()[first]
    editor._accept()
    version = PipelineStore(project).save(
        "Graph", source.source_id, editor.steps, positions=editor.positions
    )
    restored = PipelineStore(project).list_versions()[0]
    assert restored.positions[first] == position
    assert execute(project, version.version_id).accepted == 4


def test_schedules_once_interval_failure_and_history(workspace):
    _, project, (source, _) = workspace
    version = PipelineStore(project).save("Sales", source.source_id, sales_steps())
    store = ScheduleStore(project)
    now = datetime.now(UTC).replace(microsecond=0)
    once = store.save(version.version_id, now)
    assert execute_due(project, now)[0] == "completed"
    assert execute_due(project, now) is None
    assert not next(s for s in store.list() if s.schedule_id == once.schedule_id).enabled
    repeat = store.save(version.version_id, now - timedelta(minutes=10), 3)
    assert execute_due(project, now)[0] == "completed"
    assert datetime.fromisoformat(
        next(s.next_at for s in store.list() if s.schedule_id == repeat.schedule_id)
    ) == now + timedelta(minutes=2)
    assert execute_due(project, now) is None
    source.path.write_text("changed", encoding="utf-8")
    assert execute_due(project, now + timedelta(minutes=2))[0] == "failed"
    assert len(store.history()) == 3
    assert {r.status for r in AnalyticsStore(project).list_runs()} == {"completed", "failed"}


def test_stage_e_desktop_join_import_schedule(qtbot, workspace, tmp_path):
    catalog, project, (left, right) = workspace
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.navigate("import")
    page = window._pages["import"]
    page.sources.setCurrentIndex(page.sources.findData(right.source_id))
    page.preview_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.table.rowCount() == 5
    window.navigate("joins")
    join = window._pages["joins"]
    join.left.setCurrentIndex(join.left.findData(left.source_id))
    join.right.setCurrentIndex(join.right.findData(right.source_id))
    join.mode.setCurrentText("full")
    join.preview.click()
    qtbot.waitUntil(lambda: not join.busy, timeout=10000)
    assert join.result_table.rowCount() == 5 and join.issue_table.rowCount() == 5
    join.save.click()
    qtbot.waitUntil(lambda: not join.busy, timeout=10000)
    assert len(SourceStore(project).list_sources()) == 3
    version = PipelineStore(project).save("Scheduled sales", left.source_id, sales_steps())
    ScheduleStore(project).save(version.version_id, datetime.now(UTC))
    window.navigate("overview")
    scheduler = window._pages["schedules"]
    qtbot.waitUntil(
        lambda: bool(ScheduleStore(project).history()) and not scheduler.busy, timeout=15000
    )
    assert ScheduleStore(project).history()[0][1] == "completed"
    window.navigate("schedules")
    assert scheduler.history.rowCount() == 1
    window.navigate("history")
    assert window._pages["history"].clean_table.rowCount() == 4
    window.close()


def test_existing_workspace_schema_compatibility(workspace):
    _, project, (source, _) = workspace
    pipeline = PipelineStore(project).save("Legacy", source.source_id, sales_steps())
    # Simulate the exact prior schema: saved sources lack the table key and
    # pipeline versions have no layout or source revision column.
    with sqlite3.connect(project.database_path) as db:
        options = source.options.to_dict()
        del options["table"]
        db.execute(
            "UPDATE sources SET read_options=? WHERE source_id=?",
            (json.dumps(options), source.source_id),
        )
        db.execute("ALTER TABLE pipeline_versions DROP COLUMN layout_json")
        db.execute("ALTER TABLE pipeline_versions DROP COLUMN source_revision_json")
    saved = next(s for s in SourceStore(project).list_sources() if s.source_id == source.source_id)
    SourceStore(project).save_overrides(saved, {"Quantity": {"type": "integer", "date_format": ""}})
    legacy = PipelineStore(project).list_versions()[0]
    assert not legacy.positions and legacy.source_revision is None
    second = PipelineStore(project).save(
        "Legacy",
        source.source_id,
        sales_steps(),
        pipeline_id=pipeline.pipeline_id,
        positions={sales_steps()[0].step_id: [30, 30]},
    )
    assert second.version_no == 2 and len(PipelineStore(project).list_versions()) == 2


def test_sqlite_ui_and_schedule_other_project(qtbot, workspace, tmp_path):
    catalog, project, (source, _) = workspace
    version = PipelineStore(project).save("Background", source.source_id, sales_steps())
    ScheduleStore(project).save(version.version_id, datetime.now(UTC))
    second = catalog.create_project("Other", "", tmp_path / "projects")
    path = tmp_path / "lookup.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE lookup (id TEXT, name TEXT)")
        db.execute("INSERT INTO lookup VALUES ('001','Test')")
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    assert window.active_project.project_id == second.project_id
    window.navigate("import")
    page = window._pages["import"]
    page.path.setText(str(path))
    page.load_sheets.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.sheet.currentText() == "lookup"
    page.preview_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert page.preview.rows == (("001", "Test"),)
    page.save_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    assert SourceStore(second).list_sources()[0].options.table == "lookup"
    window.navigate("overview")
    schedule = window._pages["schedules"]
    qtbot.waitUntil(
        lambda: bool(ScheduleStore(project).history()) and not schedule.busy, timeout=15000
    )
    assert ScheduleStore(project).history()[0][1] == "completed"
    assert window.active_project.project_id == second.project_id
    assert AnalyticsStore(second).list_runs() == []
    window.close()
