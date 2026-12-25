"""Release acceptance, invalid-file isolation, execution lease, and crash recovery."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.engine.scheduler import execute_due
from dataflow.release_check import release_check
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import ProjectBusy, execution_lease, recover_project
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


@pytest.fixture
def prepared(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Recovery", "", tmp_path / "projects")
    path = tmp_path / "sales.csv"
    path.write_bytes((Path(__file__).parents[1] / "samples" / "sales.csv").read_bytes())
    source = SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), load_dataset(path).columns
    )
    version = PipelineStore(project).save("Sales", source.source_id, sales_steps())
    return catalog, project, source, version


def test_actual_abrupt_process_recovery(prepared):
    catalog, project, source, version = prepared
    first = execute(project, version.version_id)
    assert first.status == "completed"
    code = """
import os,sys
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.recovery import execution_lease
project=ProjectStore(sys.argv[1]).active_project()
with execution_lease(project):
    run=AnalyticsStore(project).start(PipelineStore(project).list_versions()[0], SourceStore(project).list_sources()[0])
    print(run, flush=True)
    os._exit(17)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code, str(catalog.catalog_path)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 17, proc.stderr
    abandoned = proc.stdout.strip().splitlines()[-1]
    store = AnalyticsStore(project)
    assert store.get(abandoned).status == "running"
    assert recover_project(project) == (1, 0)
    assert recover_project(project) == (0, 0)
    assert store.get(abandoned).status == "failed" and "Interrupted" in store.get(abandoned).error
    assert sum(r[-1] for r in store.clean(first.run_id)) == 430000
    assert fingerprint(source.path) == source.fingerprint
    assert execute(project, version.version_id).accepted == 4


def test_active_lease_prevents_recovery(prepared):
    _, project, _, version = prepared
    with execution_lease(project):
        with pytest.raises(ProjectBusy):
            recover_project(project)
        with pytest.raises(ProjectBusy):
            execute(project, version.version_id)
    assert AnalyticsStore(project).list_runs() == []


def test_pipeline_source_revision_and_latest_saved_schedule(prepared):
    _, project, source, pinned = prepared
    pipelines = PipelineStore(project)
    latest = pipelines.save("Recurring sales", source.source_id, sales_steps(), follow_source=True)
    assert pinned.source_revision == source
    assert latest.source_revision is None

    replacement = source.path.with_name("replacement.csv")
    original_bytes = source.path.read_bytes()
    original = source.path.read_text(encoding="utf-8-sig")
    replacement.write_text(original.replace(",500", ",700").replace(",", ";"), encoding="utf-8")
    options = ReadOptions(delimiter=";")
    SourceStore(project).save(
        replacement, options, fingerprint(replacement), source.columns, source_id=source.source_id
    )
    assert next(v for v in pipelines.list_versions() if v.version_id == pinned.version_id) == pinned

    first = execute(project, pinned.version_id)
    assert first.status == "completed" and first.accepted == 4
    source.path.write_text(original + "\n", encoding="utf-8")
    changed = execute(project, pinned.version_id)
    assert changed.status == "failed" and "Source changed" in changed.error
    assert AnalyticsStore(project).get(first.run_id).status == "completed"

    now = datetime.now(UTC)
    ScheduleStore(project).save(latest.version_id, now)
    status, run_id, error = execute_due(project, now)
    assert status == "completed", error
    results = AnalyticsStore(project)
    assert results.get(run_id).source == replacement.name
    assert sum(row[-1] for row in results.clean(run_id)) == 530000

    moved = source.path.with_name("relinked.csv")
    moved.write_bytes(original_bytes)
    source.path.unlink()
    assert fingerprint(moved) == source.fingerprint
    SourceStore(project).save(
        moved, source.options, source.fingerprint, source.columns, source_id=source.source_id
    )
    relinked = execute(project, pinned.version_id)
    assert relinked.status == "completed", relinked.error


def test_managed_source_and_pin_follow_workspace_into_another_catalog(prepared, tmp_path):
    _, project, source, _ = prepared
    managed = project.workspace / "managed.csv"
    managed.write_bytes(source.path.read_bytes())
    saved = SourceStore(project).save(
        managed, source.options, source.fingerprint, source.columns, source_id=source.source_id
    )
    version = PipelineStore(project).save("Portable sales", saved.source_id, sales_steps())
    relocated = tmp_path / "relocated"
    project.workspace.rename(relocated)
    catalog = ProjectStore(tmp_path / "new-catalog.sqlite")
    reopened = catalog.register_existing(relocated / "project.sqlite")
    assert SourceStore(reopened).list_sources()[0].path == relocated / managed.name
    run = execute(reopened, version.version_id)
    assert run.status == "completed", run.error
    assert run.accepted == 4


def test_try_sample_project_opens_completed_sales_run(qtbot, tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    window = MainWindow(catalog, tmp_path / "projects")
    qtbot.addWidget(window)
    window.show()
    window._pages["overview"].sample.click()
    assert window.current_page == "history"
    history = window._pages["history"]
    qtbot.waitUntil(lambda: not history.busy, timeout=20000)
    assert history.clean_table.rowCount() == 4
    assert history.review_table.rowCount() == 2
    project = catalog.active_project()
    assert project.name == "Sample sales"
    assert SourceStore(project).list_sources()[0].path.parent == project.workspace


def test_schedule_reconciliation(prepared):
    _, project, source, version = prepared
    completed = execute(project, version.version_id)
    schedules = ScheduleStore(project)
    now = datetime.now(UTC)
    schedules.save(version.version_id, now)
    occurrence, _ = schedules.claim_due(now)
    schedules.link_run(occurrence, completed.run_id)
    schedules.save(version.version_id, now)
    pending, _ = schedules.claim_due(now)
    assert pending != occurrence
    interrupted = AnalyticsStore(project).start(version, source)
    schedules.link_run(pending, interrupted)
    assert recover_project(project) == (1, 2)
    by_run = {row[2]: row[1] for row in schedules.history()}
    assert by_run == {completed.run_id: "completed", interrupted: "failed"}
    assert schedules.claim_due(now) is None


@pytest.mark.parametrize(
    "suffix,content",
    [
        (".json", b"[{"),
        (".xlsx", b"broken workbook"),
        (".parquet", b"wrong bytes"),
        (".csv", b"a,b\n1,2,3\n"),
        (".db", b"not sqlite"),
    ],
)
def test_invalid_input_never_mutated(tmp_path, suffix, content):
    path = tmp_path / ("broken" + suffix)
    path.write_bytes(content)
    with pytest.raises(ReaderError):
        preview_dataset(path, ReadOptions(table="x"))
    assert path.read_bytes() == content


def test_packaged_acceptance_contract(qapp, tmp_path):
    report = tmp_path / "report.json"
    assert release_check(qapp, report) == 0, report.read_text(encoding="utf-8")
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["status"] == "passed"
    assert set(data["checks"]) == {
        "sales", "attendance", "exports", "join", "schedule", "ui", "bulk_import", "sql_workspace",
        "schema_guard", "data_quality",
        "datatime", "data_lineage", "workflow", "database_connectors",
        "dashboards", "file_automation", "pdf_reports",
    }
