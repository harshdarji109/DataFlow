"""Bulk import through the reader, storage and desktop entry points."""

from pathlib import Path

import pytest

from dataflow.engine.bulk_import import (
    BulkCancelled,
    bulk_manifest,
    bulk_origin,
    inspect_bulk,
    plan_bulk,
    publish_bulk,
)
from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


@pytest.fixture
def workspace(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    return catalog, catalog.create_project("Bulk", "", tmp_path / "projects")


def test_bulk_import_reordered_missing_and_origins(workspace, phase0_sales_workbooks):
    catalog, project = workspace
    paths = [phase0_sales_workbooks[m] for m in ("jan", "feb", "mar")]
    before = [fingerprint(p) for p in paths]
    inspection = inspect_bulk([(p, ReadOptions(sheet="Sales")) for p in paths])
    plan = plan_bulk(inspection)
    assert plan.count == 300 and len(plan.sample) == 100
    source = publish_bulk(project, plan, "Quarter sales")
    assert publish_bulk(project, plan, "Quarter sales") == source
    assert len(SourceStore(project).list_sources()) == 1
    rows = load_dataset(source.path).records()
    assert [row["Order ID"] for row in rows] == [f"{i:04d}" for i in range(1, 301)]
    assert rows[100]["Quantity"] == "2" and rows[200]["Region"] == ""
    assert rows[0]["Customer ID"] == "001" and rows[0]["Unit price"] == "12.50"
    assert before == [fingerprint(p) for p in paths]
    reopened = ProjectStore(catalog.catalog_path).active_project()
    origin = bulk_origin(reopened, source.source_id, 201)
    assert Path(origin["path"]) == paths[2] and origin["source_row"] == 1
    assert origin["options"]["sheet"] == "Sales"
    assert len(origin["input_revision_id"]) == 64
    assert bulk_origin(reopened, source.source_id, 301) is None
    version = PipelineStore(reopened).save("Sales", source.source_id, sales_steps())
    run = execute(reopened, version.version_id)
    assert (run.status, run.input_count, run.accepted) == ("completed", 300, 300), run.error


def test_bulk_explicit_mapping_and_validation(workspace, phase0_sales_workbooks):
    _, project = workspace
    options = ReadOptions(sheet="Sales")
    files = inspect_bulk(
        [(phase0_sales_workbooks[name], options) for name in ("jan", "schema_changed")]
    )
    with pytest.raises(ReaderError, match="unique"):
        plan_bulk(files, [{}, {"Units": "Product"}])
    plan = plan_bulk(files, [{}, {"Units": "Quantity"}])
    assert "Units" not in plan.columns and "Discount %" in plan.columns
    source = publish_bulk(project, plan)
    rows = load_dataset(source.path).records()
    assert rows[101]["Quantity"] == "two" and rows[101]["Unit price"] == ""
    assert rows[0]["Discount %"] == ""
    assert bulk_manifest(project, source.source_id)["row_count"] == 102


def test_bulk_cancel_changed_input_and_rollback(workspace, tmp_path, monkeypatch):
    _, project = workspace
    path = tmp_path / "orders.csv"
    path.write_text("ID,Quantity\n001,2\n", encoding="utf-8")
    missing = tmp_path / "missing.csv"
    statuses = []
    with pytest.raises(ReaderError, match="missing.csv"):
        inspect_bulk(
            [(path, ReadOptions()), (missing, ReadOptions())],
            progress=lambda index, status: statuses.append((index, status)),
        )
    assert statuses[0] == (0, "1") and statuses[1][1].startswith("Error:")
    plan = plan_bulk(inspect_bulk([(path, ReadOptions())]))
    with pytest.raises(BulkCancelled):
        publish_bulk(project, plan, cancel=lambda: True)
    path.write_text("ID,Quantity\n001,3\n", encoding="utf-8")
    with pytest.raises(ReaderError, match="changed"):
        publish_bulk(project, plan)
    plan = plan_bulk(inspect_bulk([(path, ReadOptions())]))

    checks = 0

    def cancel_late():
        nonlocal checks
        checks += 1
        return checks >= 4

    with pytest.raises(BulkCancelled):
        publish_bulk(project, plan, cancel=cancel_late)
    assert SourceStore(project).list_sources() == []
    assert list((project.workspace / "imports").iterdir()) == []

    def fail(*args, **kwargs):
        raise RuntimeError("simulated registration failure")

    with monkeypatch.context() as patch:
        patch.setattr(SourceStore, "_save", fail)
        with pytest.raises(RuntimeError, match="simulated"):
            publish_bulk(project, plan)
    assert SourceStore(project).list_sources() == []
    assert list((project.workspace / "imports").iterdir()) == []
    assert publish_bulk(project, plan).path.is_file()


def test_bulk_import_desktop(workspace, phase0_sales_workbooks, qtbot):
    catalog, _ = workspace
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("import")
    page = window._pages["import"]
    page.bulk_button.click()
    dialog = page.bulk_dialog
    qtbot.waitUntil(dialog.isVisible)
    dialog.add_paths([phase0_sales_workbooks[name] for name in ("jan", "feb", "mar")])
    dialog.inspect.click()
    qtbot.waitUntil(lambda: dialog.task is None, timeout=15000)
    assert dialog.plan.count == 300
    assert dialog.publish.isEnabled()
    dialog.publish.click()
    qtbot.waitUntil(lambda: page.bulk_dialog is None, timeout=15000)
    assert len(page.saved) == 1 and page.origins_button.isVisible()
    page.preview_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.preview.truncated and page.table.rowCount() == 100
