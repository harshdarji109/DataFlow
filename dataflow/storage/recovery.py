"""Exclusive project execution lease, released by the OS even on process termination."""

import os
from contextlib import contextmanager
from threading import Lock

from dataflow.storage.metadata import ProjectError, _connect
from dataflow.storage.sources import SourceStore

_guard = Lock()
_locks = {}


class ProjectBusy(ProjectError):
    """Another execution owns this project's lease."""


@contextmanager
def execution_lease(project):
    with _connect(project.database_path, mode="ro") as db:
        SourceStore(project)._verify(db, write=True)
    path = project.workspace / ".execution.lock"
    with _guard:
        local = _locks.setdefault(str(path.resolve()).casefold(), Lock())
    if not local.acquire(blocking=False):
        raise ProjectBusy("Another execution is active in this project.")
    try:
        with path.open("a+b") as stream:
            if not stream.tell():
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ProjectBusy("Another process owns this project's execution lease.") from exc
            # Closing the handle releases the OS lock; never unlink the lock file.
            yield
    finally:
        local.release()


def recover_locked(project):
    """Caller owns the execution lease. Never replay an interrupted run silently."""
    from dataflow.storage.analytics import AnalyticsStore
    from dataflow.storage.schedules import ScheduleStore

    store = AnalyticsStore(project)
    recovered = store.recover_interrupted()
    runs = {run.run_id: run for run in store.list_runs()}
    from dataflow.storage.workflows import WorkflowStore
    workflow_store = WorkflowStore(project)
    workflow_recovered = workflow_store.recover_interrupted()
    workflow_runs = {run["run_id"]: run for run in workflow_store.history()}
    schedule_recovered = ScheduleStore(project).recover_interrupted(runs)
    schedule_recovered += ScheduleStore(project, workflow=True).recover_interrupted(workflow_runs)
    from dataflow.storage.connections import ConnectionStore
    from dataflow.storage.triggers import TriggerStore
    trigger_recovered = TriggerStore(project).recover_interrupted(runs, workflow_runs)
    return recovered + workflow_recovered + ConnectionStore(project).recover_interrupted(), schedule_recovered + trigger_recovered


def recover_project(project):
    with execution_lease(project):
        return recover_locked(project)


def recover_catalog(catalog):
    recovered, errors = 0, []
    for project in catalog.list_projects():
        if not project.available or project.archived:
            continue
        try:
            recovered += sum(recover_project(project))
        except ProjectBusy:
            continue
        except Exception as exc:  # noqa: BLE001 - isolate unavailable workspaces
            errors.append(f"{project.name}: {exc}")
    return recovered, errors
