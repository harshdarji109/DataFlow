"""Execute one due schedule via the same durable runner as manual executions."""

from datetime import UTC, datetime

from dataflow.engine.runner import execute_locked
from dataflow.storage.recovery import ProjectBusy, execution_lease, recover_locked
from dataflow.storage.schedules import ScheduleStore, utc_text
from dataflow.storage.triggers import TriggerStore
from dataflow.storage.workflows import WorkflowStore


def execute_due(project, now=None):
    with execution_lease(project):
        recover_locked(project)
        return _due_locked(project, now or datetime.now(UTC))


def _due_locked(project, now):
    store = ScheduleStore(project)
    claimed = store.claim_due(now or datetime.now(UTC))
    if not claimed:
        store = ScheduleStore(project, workflow=True)
        claimed = store.claim_due(now or datetime.now(UTC))
        if not claimed:
            from dataflow.engine.file_triggers import execute_file_due_locked

            return execute_file_due_locked(project, now)
        occurrence, version = claimed
        try:
            run_id, _, _ = WorkflowStore(project).run_locked(
                version, on_started=lambda run_id: store.link_run(occurrence, run_id)
            )
        except Exception as exc:  # noqa: BLE001 - report operation failure
            store.finish(occurrence, "failed", detail=str(exc))
            return "failed", None, str(exc)
        run = next(r for r in WorkflowStore(project).history() if r["run_id"] == run_id)
        detail = _report(project, store, occurrence, run["status"], run_id, run["error"])
        store.finish(occurrence, run["status"], run_id, detail)
        return run["status"], run_id, detail
    occurrence, version = claimed
    try:
        run = execute_locked(
            project, version, on_started=lambda run_id: store.link_run(occurrence, run_id)
        )
    except Exception as exc:  # noqa: BLE001 - record scheduling service failure
        store.finish(occurrence, "failed", detail=str(exc))
        return "failed", None, str(exc)
    detail = _report(project, store, occurrence, run.status, run.run_id, run.error)
    store.finish(occurrence, run.status, run.run_id, detail)
    return run.status, run.run_id, detail


def _report(project, store, occurrence, status, run_id, detail):
    if status != "completed":
        return detail
    try:
        format = store.report_format(occurrence)
        if format:
            from dataflow.reports.scheduled_report import scheduled_report

            return f"Report: {scheduled_report(project, run_id, store.workflow, format).name}"
    except Exception as exc:  # noqa: BLE001 - data publication has completed
        return f"Run completed; report failed: {exc}"
    return detail


def eligible(project, now):
    return any(
        s.enabled and s.next_at <= utc_text(now)
        for workflow in (False, True)
        for s in ScheduleStore(project, workflow=workflow).list()
    ) or any(t.enabled for t in TriggerStore(project).list())


def poll_projects(projects, now=None):
    now = now or datetime.now(UTC)
    for project in projects:
        if not project.available or project.archived or not eligible(project, now):
            continue
        try:
            result = execute_due(project, now)
        except ProjectBusy:
            continue
        if result:
            return project.name, result
    return None
