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


def test_automation_ui(qtbot, setup, tmp_path, monkeypatch):
    from dataflow.ui import schedule_page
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
    page.stable.setValue(2)
    page.trigger_add.click()
    assert TriggerStore(project).list()
    page.trigger_selection.setCurrentIndex(1)
    page.trigger_disable.click()
    assert not TriggerStore(project).list()[0].enabled
    page.trigger_enable.click()
    assert TriggerStore(project).list()[0].enabled
    path.write_text("ID,Name\n3,Automated\n", encoding="utf-8")
    base_now = datetime.now(UTC)

    class _StepDatetime(datetime):
        current = base_now

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is None else cls.current.astimezone(tz)

    monkeypatch.setattr(schedule_page, "datetime", _StepDatetime)
    page.poll()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)
    _StepDatetime.current = base_now + timedelta(seconds=3)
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


def test_poll_projects_isolates_eligible_failure(tmp_path):
    from dataflow.engine.scheduler import poll_projects

    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    broken = catalog.create_project("Alpha Broken", "", tmp_path / "p1")
    good = catalog.create_project("Zeta Good", "", tmp_path / "p2")
    src_path = good.workspace / "in.csv"
    src_path.write_text("ID,Name\n1,OK\n", encoding="utf-8")
    src = SourceStore(good).save(src_path, ReadOptions(), fingerprint(src_path), ("ID", "Name"))
    version = PipelineStore(good).save(
        "Good pipe",
        src.source_id,
        [Step("trim", "transformation", {"mode": "text", "columns": ["Name"], "operation": "trim"})],
    )
    now = datetime.now(UTC)
    ScheduleStore(good).save(version.version_id, now)
    # Corrupt the first project's SQLite file after listing so eligible() raises on broken.
    projects = catalog.list_projects()
    broken.database_path.write_bytes(b"corrupted sqlite database bytes")
    outcome = poll_projects(projects, now)
    assert outcome is not None
    assert outcome[0] == "Zeta Good"
    assert outcome[1][0] == "completed"


def test_trigger_blocks_all_managed_workspace_paths_on_save_and_scan(setup):
    import sqlite3
    from contextlib import closing
    from dataclasses import asdict
    from uuid import uuid4

    from dataflow.storage.metadata import ProjectError

    project, source, version = setup
    store = TriggerStore(project)
    managed_folders = (
        "restored",
        "workflows",
        "database",
        "revisions",
        "scheduled-reports",
        "trigger-inputs",
        "joins",
        "imports",
    )
    blocked_targets = [(project.workspace, True)]
    for folder_name in managed_folders:
        folder = project.workspace / folder_name
        folder.mkdir(exist_ok=True)
        blocked_targets.append((folder, True))
        file_target = folder / "blocked.csv"
        file_target.write_text("ID,Name\n1,Bad\n", encoding="utf-8")
        blocked_targets.append((file_target, False))

    for special_name in ("analytics.duckdb", ".execution.lock"):
        special = project.workspace / special_name
        special.write_text("ID,Name\n1,Bad\n", encoding="utf-8")
        blocked_targets.append((special, False))
    blocked_targets.append((project.database_path, False))

    for target, is_folder in blocked_targets:
        with pytest.raises(ProjectError):
            store.save(
                FileTrigger(
                    version.version_id,
                    source.source_id,
                    str(target),
                    folder=is_folder,
                    pattern="*.csv",
                    stable_seconds=2,
                )
            )

    # Also verify scan() ignores any pre-existing/crafted trigger pointing inside managed paths.
    valid_outside = project.workspace.parent / "valid.csv"
    valid_outside.write_text("ID,Name\n1,Valid\n", encoding="utf-8")
    seed = store.save(FileTrigger(version.version_id, source.source_id, str(valid_outside), stable_seconds=2))
    with closing(sqlite3.connect(project.database_path)) as db, db:
        db.execute("DELETE FROM file_triggers WHERE trigger_id=?", (seed.trigger_id,))
        for target, is_folder in blocked_targets:
            trig = FileTrigger(
                version_id=version.version_id,
                source_id=source.source_id,
                path=target.relative_to(project.workspace).as_posix()
                if target != project.workspace
                else ".",
                folder=is_folder,
                pattern="*",
                stable_seconds=2,
                trigger_id=uuid4().hex,
                options=source.options.to_dict(),
                suffix=".csv",
            )
            db.execute(
                "INSERT INTO file_triggers VALUES (?, ?)",
                (trig.trigger_id, json.dumps(asdict(trig))),
            )
    now = datetime.now(UTC)
    with execution_lease(project):
        assert store.scan(now) is None
        assert store.scan(now + timedelta(seconds=5)) is None
        with closing(sqlite3.connect(project.database_path)) as db:
            assert db.execute("SELECT count(*) FROM trigger_observations").fetchone()[0] == 0
    assert not store.history()


def test_symlink_rejection_triggers_revisions_and_lineage(setup, tmp_path):
    from dataflow.storage.lineage import _legacy_join
    from dataflow.storage.metadata import ProjectError
    from dataflow.storage.source_revisions import RevisionStore

    project, source, version = setup
    real_csv = tmp_path / "real.csv"
    real_csv.write_text("ID,Name\n1,Real\n", encoding="utf-8")
    link_csv = tmp_path / "link.csv"
    try:
        link_csv.symlink_to(real_csv)
    except OSError:
        pytest.skip("Symlink creation unavailable in this environment.")

    # TriggerStore.save rejects symlinked file.
    with pytest.raises(ProjectError):
        TriggerStore(project).save(
            FileTrigger(version.version_id, source.source_id, str(link_csv), stable_seconds=2)
        )

    # RevisionStore rejects symlinked source path (swapped after registration) and symlinked revision target.
    swap_csv = tmp_path / "swap.csv"
    swap_csv.write_text("ID,Name\n1,Swap\n", encoding="utf-8")
    swap_source = SourceStore(project).save(
        swap_csv, ReadOptions(), fingerprint(swap_csv), ("ID", "Name")
    )
    swap_csv.unlink()
    swap_csv.symlink_to(real_csv)
    with pytest.raises(ProjectError):
        RevisionStore(project).capture(swap_source.source_id)

    revisions_dir = project.workspace / "revisions"
    revisions_dir.mkdir(exist_ok=True)
    real_source = SourceStore(project).save(
        real_csv, ReadOptions(), fingerprint(real_csv), ("ID", "Name")
    )
    sym_rev = revisions_dir / f"{real_source.fingerprint}.csv"
    sym_rev.symlink_to(real_csv)
    with pytest.raises(ProjectError):
        RevisionStore(project).capture(real_source.source_id)

    # lineage._legacy_join rejects symlinked join file.
    joins_dir = project.workspace / "joins"
    joins_dir.mkdir(exist_ok=True)
    sym_join = joins_dir / "join-sym.csv"
    sym_join.symlink_to(real_csv)
    assert (
        _legacy_join(
            project,
            {
                "path": "joins/join-sym.csv",
                "fingerprint": fingerprint(real_csv),
                "options": ReadOptions().to_dict(),
                "columns": ("ID", "Name"),
            },
            1,
        )
        is None
    )


def test_execute_locked_permission_error_triggers_transient_retry(setup, tmp_path, monkeypatch):
    from dataflow.engine import file_triggers, runner

    assert not file_triggers.transient(None)
    assert not file_triggers.transient("")

    project, source, version = setup
    incoming = tmp_path / "transient.csv"
    incoming.write_text("ID,Name\n2, RetryReal \n", encoding="utf-8")
    now = datetime.now(UTC)
    TriggerStore(project).save(
        FileTrigger(
            version.version_id,
            source.source_id,
            str(incoming),
            stable_seconds=2,
            retries=1,
            backoff_seconds=1,
        )
    )
    assert execute_due(project, now) is None

    original_run_source = runner.run_source
    attempts = {"count": 0}

    def transient_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            # Message intentionally omits text hints so retry depends on PermissionError type.
            raise PermissionError("opaque OS file lock")
        return original_run_source(*args, **kwargs)

    monkeypatch.setattr(runner, "run_source", transient_once)
    first = execute_due(project, now + timedelta(seconds=3))
    assert first[0] == "retry"
    second = execute_due(project, now + timedelta(seconds=5))
    assert second[0] == "completed"
    assert AnalyticsStore(project).clean(second[1]) == [("2", "RetryReal")]

