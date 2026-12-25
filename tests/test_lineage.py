from pathlib import Path

from dataflow.engine.bulk_import import inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.demo import sales_steps
from dataflow.engine.joins import join_sources, save_join
from dataflow.engine.lineage import trace_run
from dataflow.engine.pipeline import PipelineCancelled, Step
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.reports.exporters import export_run
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


def test_chained_join_bulk_lineage_and_field_changes(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Lineage", "", tmp_path / "projects")
    paths = [tmp_path / "orders1.csv", tmp_path / "orders2.csv"]
    for path, order, product in zip(paths, ("001", "002"), (" mouse ", "Keyboard"), strict=True):
        path.write_text(
            f"Order ID,Product,Quantity,Unit price\n{order},{product},2,500\n", encoding="utf-8"
        )
    bulk = publish_bulk(project, plan_bulk(inspect_bulk([(p, ReadOptions()) for p in paths])))
    left = bulk
    for name, fields, values in [("city", "City", "Pune"), ("status", "Status", "Shipped")]:
        path = tmp_path / f"{name}.csv"
        path.write_text(f"Order ID,{fields}\n001,{values}\n002,{values}\n", encoding="utf-8")
        right = SourceStore(project).save(
            path, ReadOptions(), fingerprint(path), preview_dataset(path).columns
        )
        joined = join_sources(left, right, ["Order ID"], ["Order ID"], "inner")
        left, _ = save_join(project, joined, left, right, ["Order ID"], ["Order ID"], "inner")
    version = PipelineStore(project).save("Sales", left.source_id, sales_steps())
    run = execute(project, version.version_id)
    assert run.status == "completed", run.error
    export_run(AnalyticsStore(project), run.run_id, tmp_path / "result.csv")
    trace = trace_run(project, run.run_id, 1)
    assert {Path(origin.path).name for origin in trace.origins} == {
        "orders1.csv",
        "city.csv",
        "status.csv",
    }
    assert all(origin.row == 1 for origin in trace.origins)
    assert (
        trace.detailed
        and trace.clean["Product"] == "Mouse"
        and trace.clean["Revenue paise"] == 100000
    )
    assert any(c[1] == "Modified" and c[2] == "Product" for c in trace.changes)
    assert any(c[1] == "Derived" and c[2] == "Revenue paise" for c in trace.changes)
    assert trace.exports[0][0] == "clean"
    restored = RevisionStore(project).restore_run(run.run_id)
    replay = PipelineStore(project).save(
        "Restored", restored.source_id, [Step("dedupe", "duplicates")]
    )
    rerun = execute(project, replay.version_id)
    restored_trace = trace_run(project, rerun.run_id, 1)
    assert {Path(origin.path).name for origin in restored_trace.origins} == {
        "orders1.csv",
        "city.csv",
        "status.csv",
    }


def test_legacy_lineage_and_desktop(phase0_legacy_workspace, qtbot):
    catalog, project = phase0_legacy_workspace
    (run,) = AnalyticsStore(project).list_runs()
    trace = trace_run(project, run.run_id, 2)
    assert trace.status == "excluded" and not trace.detailed and trace.review
    assert trace.origins[0].row == 2
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("lineage")
    page = window._pages["lineage"]
    page.row.setValue(2)
    page.trace_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.trace and page.origins.rowCount() == 1 and page.graph.scene().items()


def test_cancelled_publication_keeps_prior_lineage(phase0_legacy_workspace, monkeypatch):
    from dataflow.storage import analytics as module

    _, project = phase0_legacy_workspace
    (version,) = PipelineStore(project).list_versions()
    completed = execute(project, version.version_id)
    previous = trace_run(project, completed.run_id, 3)
    insert = module._insert_rows

    def fail_changes(db, table, rows, width, checkpoint):
        insert(db, table, rows, width, checkpoint)
        if table == "field_changes":
            raise PipelineCancelled("Cancelled during lineage publication.")

    monkeypatch.setattr(module, "_insert_rows", fail_changes)
    cancelled = execute(project, version.version_id)
    assert cancelled.status == "cancelled"
    with AnalyticsStore(project).connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM field_changes WHERE run_id=?", [cancelled.run_id]
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM lineage_runs WHERE run_id=?", [cancelled.run_id]
            ).fetchone()[0]
            == 0
        )
    assert trace_run(project, completed.run_id, 3) == previous
