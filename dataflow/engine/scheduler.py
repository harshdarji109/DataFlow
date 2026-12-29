"""Execute one due schedule via the same durable runner as manual executions."""

import sqlite3
from datetime import UTC, datetime

from dataflow.engine.runner import execute_locked
from dataflow.storage.metadata import ProjectError
from dataflow.storage.recovery import ProjectBusy, execution_lease, recover_locked
from dataflow.storage.schedules import ScheduleStore, utc_text
from dataflow.storage.triggers import TriggerStore
from dataflow.storage.workflows import WorkflowStore


def execute_due(project, now=None, *, before_report=None, defer_report=False, on_report=None):
    with execution_lease(project):
        recover_locked(project)
        return _due_locked(
            project,
            now or datetime.now(UTC),
            before_report=before_report,
            defer_report=defer_report,
            on_report=on_report,
        )


def _due_locked(project, now, *, before_report=None, defer_report=False, on_report=None):
    store = ScheduleStore(project)
    claimed = store.claim_due(now or datetime.now(UTC))
    if not claimed:
        store = ScheduleStore(project, workflow=True)
        claimed = store.claim_due(now or datetime.now(UTC))
        if not claimed:
            from dataflow.engine.file_triggers import execute_file_due_locked

            return execute_file_due_locked(
                project,
                now,
                before_report=before_report,
                defer_report=defer_report,
                on_report=on_report,
            )
        occurrence, version = claimed
        try:
            run_id, _, _ = WorkflowStore(project).run_locked(
                version, on_started=lambda run_id: store.link_run(occurrence, run_id)
            )
        except Exception as exc:  # noqa: BLE001 - report operation failure
            store.finish(occurrence, "failed", detail=str(exc))
            return "failed", None, str(exc)
        run = next(r for r in WorkflowStore(project).history() if r["run_id"] == run_id)
        detail = _report(
            project,
            store,
            occurrence,
            run["status"],
            run_id,
            run["error"],
            before_report=before_report,
            defer_report=defer_report,
            on_report=on_report,
        )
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
    detail = _report(
        project,
        store,
        occurrence,
        run.status,
        run.run_id,
        run.error,
        before_report=before_report,
        defer_report=defer_report,
        on_report=on_report,
    )
    store.finish(occurrence, run.status, run.run_id, detail)
    return run.status, run.run_id, detail


def _report(
    project,
    store,
    occurrence,
    status,
    run_id,
    detail,
    *,
    before_report=None,
    defer_report=False,
    on_report=None,
):
    if status != "completed":
        return detail
    try:
        format = store.report_format(occurrence)
        if format:
            if defer_report:
                if callable(on_report):
                    on_report(
                        (
                            project,
                            run_id,
                            store.workflow,
                            format,
                            "schedule",
                            (occurrence,),
                            True,
                        )
                    )
                return detail
            if callable(before_report):
                before_report()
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


def poll_projects(projects, now=None, *, before_report=None):
    now = now or datetime.now(UTC)
    for project in projects:
        if not project.available or project.archived:
            continue
        try:
            if not eligible(project, now):
                continue
        except (ProjectError, OSError, sqlite3.Error):
            continue
        try:
            result = execute_due(project, now, before_report=before_report)
        except ProjectBusy:
            continue
        if result:
            return project.name, result
    return None


def poll_projects_deferred(projects, now=None) -> tuple[list[tuple[str, object]], list[tuple]]:
    now = now or datetime.now(UTC)
    outcomes: list[tuple[str, object]] = []
    pending_reports: list[tuple] = []
    for project in projects:
        if not project.available or project.archived:
            continue
        try:
            if not eligible(project, now):
                continue
        except (ProjectError, OSError, sqlite3.Error):
            continue
        try:
            result = execute_due(
                project,
                now,
                defer_report=True,
                on_report=pending_reports.append,
            )
        except ProjectBusy:
            continue
        if result:
            outcomes.append((project.name, result))
    return outcomes, pending_reports
