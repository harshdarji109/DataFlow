"""File-trigger claims, snapshots, retries, restart recovery and headless operation."""

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.scheduler import execute_due
from dataflow.engine.workflow import Node
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import ProjectBusy, execution_lease
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.triggers import FileTrigger, TriggerStore
from dataflow.storage.workflows import WorkflowStore


@pytest.fixture
def setup(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Automation", "", tmp_path / "p")
    path = project.workspace / "template.csv"
    path.write_text("ID,Name\n1,Template\n", encoding="utf-8")
    source = SourceStore(project).save(path, ReadOptions(), fingerprint(path), ("ID", "Name"))
    version = PipelineStore(project).save(
        "Clean",
        source.source_id,
        [
            Step(
                "trim", "transformation", {"mode": "text", "columns": ["Name"], "operation": "trim"}
            )
        ],
    )
    return project, source, version


def test_stable_file_exactly_once_and_lineage(setup, tmp_path):
    project, source, version = setup
    folder = tmp_path / "incoming"
    folder.mkdir()
    path = folder / "new.csv"
    path.write_text("ID,Name\n", encoding="utf-8")
    now = datetime.now(UTC)
    TriggerStore(project).save(
        FileTrigger(
            version.version_id,
            source.source_id,
            str(folder),
            folder=True,
            pattern="*.csv",
            stable_seconds=2,
        )
    )
    assert execute_due(project, now) is None
    path.write_text("ID,Name\n2, Alice \n", encoding="utf-8")
    assert execute_due(project, now + timedelta(seconds=3)) is None
    assert execute_due(project, now + timedelta(seconds=4)) is None
    result = execute_due(project, now + timedelta(seconds=6))
    assert result[0] == "completed"
    assert AnalyticsStore(project).clean(result[1]) == [("2", "Alice")]
    assert execute_due(project, now + timedelta(seconds=9)) is None
    assert len(TriggerStore(ProjectStore.read_project(project.database_path)).history()) == 1
    assert source.path.read_text(encoding="utf-8").endswith("Template\n")
    from dataflow.engine.lineage import trace_run

    assert str(path) in trace_run(project, result[1], 1).origins[0].path


def test_retry_and_lease(setup, tmp_path, monkeypatch):
    project, source, version = setup
    path = tmp_path / "new.csv"
    path.write_text("ID,Name\n2, Retry \n", encoding="utf-8")
    now = datetime.now(UTC)
    TriggerStore(project).save(
        FileTrigger(
            version.version_id,
            source.source_id,
            str(path),
            stable_seconds=2,
            retries=1,
            backoff_seconds=1,
        )
    )
    assert execute_due(project, now) is None
    from dataflow.engine import file_triggers

    original = file_triggers.execute_locked

    def failing(*args, **kwargs):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(file_triggers, "execute_locked", failing)
    assert execute_due(project, now + timedelta(seconds=3))[0] == "retry"
    monkeypatch.setattr(file_triggers, "execute_locked", original)
    assert execute_due(project, now + timedelta(seconds=3)) is None
    with execution_lease(project), pytest.raises(ProjectBusy):
        execute_due(project, now + timedelta(seconds=5))
    assert execute_due(project, now + timedelta(seconds=5))[0] == "completed"
    events = TriggerStore(project).history()
    assert [e["attempt_status"] for e in events] == ["completed", "failed"]
    assert len(AnalyticsStore(project).list_runs(status="completed")) == 1


def test_workflow_trigger_and_report(qapp, setup, tmp_path):
    project, source, _ = setup
    workflow = WorkflowStore(project).save(
        "Workflow",
        [
            Node("s", "source", "Input", params={"source_id": source.source_id}),
            Node("o", "output", "Out", ("s",)),
        ],
    )
    path = tmp_path / "file.csv"
    path.write_text("ID,Name\n2,New\n", encoding="utf-8")
    TriggerStore(project).save(
        FileTrigger(
            workflow.version_id,
            source.source_id,
            str(path),
            workflow=True,
            stable_seconds=2,
            report="pdf",
        )
    )
    now = datetime.now(UTC)
    assert execute_due(project, now) is None
    result = execute_due(project, now + timedelta(seconds=3))
    assert result[0] == "completed" and "Report" in result[2]
    output = WorkflowStore(project).history()[0]["outputs"]["o"]
    assert "2,New" in (project.workspace / output["path"]).read_text(encoding="utf-8-sig")
    assert len(list((project.workspace / "scheduled-reports").glob("*.pdf"))) == 1


def test_headless_worker_schedule_and_report(setup, tmp_path):
    project, _, version = setup
    ScheduleStore(project).save(version.version_id, datetime.now(UTC), report_format="html")
    report = tmp_path / "worker.json"
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "main.py"),
            "--worker-once",
            "--project-db",
            str(project.database_path),
            "--worker-report",
            str(report),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=root,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(report.read_text())["result"][1][0] == "completed"
    assert len(list((project.workspace / "scheduled-reports").glob("*.html"))) == 1


def test_automation_ui(qtbot, setup, tmp_path):
    from dataflow.ui.main_window import MainWindow

    project, source, version = setup
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.navigate("schedules")
    page = window._pages["schedules"]
    page.timer.stop()
    page.trigger_version.setCurrentIndex(page.trigger_version.findData(version.version_id))
    page.trigger_source.setCurrentIndex(page.trigger_source.findData(source.source_id))
    path = tmp_path / "input.csv"
    page.trigger_path.setText(str(path))
    page.trigger_add.click()
    assert TriggerStore(project).list()
    page.trigger_selection.setCurrentIndex(1)
    page.trigger_disable.click()
    assert not TriggerStore(project).list()[0].enabled
    page.trigger_enable.click()
    assert TriggerStore(project).list()[0].enabled
    path.write_text("ID,Name\n3,Automated\n", encoding="utf-8")
    # The settings saved above use a five-second stability interval.
    page.poll()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    qtbot.wait(5100)
    page.poll()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert TriggerStore(project).history()[0]["status"] == "completed"


def test_overlap_dedup_and_recovery(setup, tmp_path):
    from dataflow.engine.runner import execute_locked
    from dataflow.storage.sources import SourceStore

    project, source, version = setup
    path = tmp_path / "same.csv"
    path.write_text("ID,Name\n2, Same \n", encoding="utf-8")
    store = TriggerStore(project)
    store.save(FileTrigger(version.version_id, source.source_id, str(path), stable_seconds=2))
    store.save(
        FileTrigger(
            version.version_id,
            source.source_id,
            str(tmp_path),
            folder=True,
            pattern="same.csv",
            stable_seconds=2,
        )
    )
    now = datetime.now(UTC)
    with execution_lease(project):
        store.scan(now)
        store.scan(now + timedelta(seconds=3))
        trigger, event, attempt, _number = store.claim(now + timedelta(seconds=3))
        snap = next(
            s for s in SourceStore(project).list_sources() if s.source_id == event["snapshot_id"]
        )
        run = execute_locked(
            project,
            trigger.version_id,
            source_override=snap,
            on_started=lambda rid: store.link(attempt, rid),
        )
        assert run.status == "completed"
        # Simulate a crash after the result committed but before the attempt was marked finished.
    assert execute_due(project, now + timedelta(seconds=6)) is None
    history = store.history()
    assert (
        len(history) == 1
        and history[0]["status"] == "completed"
        and history[0]["run_id"] == run.run_id
    )
    assert len(AnalyticsStore(project).list_runs(status="completed")) == 1


def test_bad_revision_is_recorded_once_and_fixed_revision_runs(setup, tmp_path):
    project, source, version = setup
    path = tmp_path / "bad.csv"
    path.write_text("ID,Name\n1,broken,extra\n", encoding="utf-8")
    store = TriggerStore(project)
    store.save(FileTrigger(version.version_id, source.source_id, str(path), stable_seconds=2))
    now = datetime.now(UTC)
    assert execute_due(project, now) is None
    assert execute_due(project, now + timedelta(seconds=3))[0] == "failed"
    assert execute_due(project, now + timedelta(seconds=6)) is None
    assert len(store.history()) == 1
    path.write_text("ID,Name\n1,Fixed\n", encoding="utf-8")
    assert execute_due(project, now + timedelta(seconds=7)) is None
    assert execute_due(project, now + timedelta(seconds=10))[0] == "completed"
    assert len(store.history()) == 2
