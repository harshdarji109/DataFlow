"""Execute a claimed input revision with the ordinary pipeline/workflow runner."""

import inspect
from datetime import UTC, datetime

from dataflow.engine.runner import execute_locked
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.triggers import TriggerStore
from dataflow.storage.workflows import WorkflowStore

_TRANSIENT_TERMS = (
    "sharing violation",
    "temporarily unavailable",
    "database is locked",
    "connection reset",
    "connection aborted",
    "connection refused",
    "broken pipe",
    "timed out",
    "permission denied",
    "errno 13",
    "winerror 5",
    "winerror 32",
    "winerror 33",
)


def transient(error):
    if error is None or error == "":
        return False
    if isinstance(error, (PermissionError, TimeoutError, ConnectionError)):
        return True
    text = str(error).strip().lower()
    if not text:
        return False
    return any(term in text for term in _TRANSIENT_TERMS)


def _supports_on_error(fn):
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "on_error" or p.kind == inspect.Parameter.VAR_KEYWORD for p in params
    )


def execute_file_due_locked(
    project, now, *, before_report=None, defer_report=False, on_report=None
):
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
    last_error = None

    def capture_error(exc):
        nonlocal last_error
        last_error = exc

    def started(identifier):
        nonlocal run_id
        run_id = identifier
        store.link(attempt, identifier)

    try:
        source = next(
            s for s in SourceStore(project).list_sources() if s.source_id == event["snapshot_id"]
        )
        if trigger.workflow:
            workflow_store = WorkflowStore(project)
            run_kwargs = {
                "source_overrides": {trigger.source_id: source},
                "on_started": started,
            }
            if _supports_on_error(workflow_store.run_locked):
                run_kwargs["on_error"] = capture_error
            run_id, _, _ = workflow_store.run_locked(trigger.version_id, **run_kwargs)
            run = next(r for r in workflow_store.history() if r["run_id"] == run_id)
            status, detail = run["status"], run["error"]
            # An independently committed destination may already have been published.
            retry = not run["outputs"] and transient(last_error or detail)
        else:
            run = execute_locked(
                project,
                trigger.version_id,
                source_override=source,
                on_started=started,
                on_error=capture_error,
            )
            status, run_id, detail = run.status, run.run_id, run.error
            retry = status == "failed" and transient(last_error or detail)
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
                    retry = status == "failed" and not run["outputs"] and transient(last_error or exc)
            else:
                run = AnalyticsStore(project).get(run_id)
                status, detail = run.status, run.error or detail
                retry = status == "failed" and transient(last_error or exc)
            if status not in ("completed", "failed", "cancelled"):
                status, retry = "failed", False
        else:
            retry = transient(last_error or exc)
    if status == "completed" and trigger.report:
        if defer_report:
            if callable(on_report):
                on_report(
                    (
                        project,
                        run_id,
                        trigger.workflow,
                        trigger.report,
                        "trigger",
                        (attempt, event["event_id"]),
                        trigger.notify,
                    )
                )
        else:
            if callable(before_report):
                before_report()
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
