"""Execute a claimed input revision with the ordinary pipeline/workflow runner."""

from datetime import UTC, datetime

from dataflow.engine.runner import execute_locked
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.triggers import TriggerStore
from dataflow.storage.workflows import WorkflowStore


def transient(error):
    text = str(error).lower()
    return isinstance(error, (PermissionError, TimeoutError, ConnectionError)) or any(
        term in text
        for term in (
            "sharing violation",
            "temporarily unavailable",
            "database is locked",
            "connection reset",
            "winerror 32",
            "winerror 33",
        )
    )


def execute_file_due_locked(project, now):
    store = TriggerStore(project)
    rejected = store.scan(now)
    claim = store.claim(now)
    if claim is None:
        return rejected
    trigger, event, attempt, number = claim
    run_id = None
    detail = None
    retry = False
    status = "failed"

    def started(identifier):
        nonlocal run_id
        run_id = identifier
        store.link(attempt, identifier)

    try:
        source = next(
            s for s in SourceStore(project).list_sources() if s.source_id == event["snapshot_id"]
        )
        if trigger.workflow:
            run_id, _, _ = WorkflowStore(project).run_locked(
                trigger.version_id, source_overrides={trigger.source_id: source}, on_started=started
            )
            run = next(r for r in WorkflowStore(project).history() if r["run_id"] == run_id)
            status, detail = run["status"], run["error"]
            # An independently committed destination may already have been published.
            retry = not run["outputs"] and transient(detail)
        else:
            run = execute_locked(
                project, trigger.version_id, source_override=source, on_started=started
            )
            status, run_id, detail = run.status, run.run_id, run.error
            retry = status == "failed" and transient(detail)
    except Exception as exc:  # noqa: BLE001 - record attempt failure
        detail = str(exc)
        # A linked run may have committed before an interrupted status update.
        if run_id:
            if trigger.workflow:
                run = next(
                    (r for r in WorkflowStore(project).history() if r["run_id"] == run_id), None
                )
                if run:
                    status, detail = run["status"], run["error"] or detail
                    retry = status == "failed" and not run["outputs"] and transient(exc)
            else:
                run = AnalyticsStore(project).get(run_id)
                status, detail = run.status, run.error or detail
                retry = status == "failed" and transient(exc)
            if status not in ("completed", "failed", "cancelled"):
                status, retry = "failed", False
        else:
            retry = transient(exc)
    if status == "completed" and trigger.report:
        from dataflow.reports.scheduled_report import scheduled_report

        try:
            path = scheduled_report(project, run_id, trigger.workflow, trigger.report)
            detail = f"Report: {path.name}"
        except Exception as exc:  # noqa: BLE001 - publication has already succeeded
            detail = f"Run completed; report failed: {exc}"
    final = store.finish(
        trigger,
        event,
        attempt,
        number,
        status,
        detail,
        max(now, datetime.now(UTC)),
        retry=retry,
        run_id=run_id,
    )
    return final, run_id, detail, trigger.notify
