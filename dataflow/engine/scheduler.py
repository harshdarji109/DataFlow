"""Execute one due schedule via the same durable runner as manual executions."""

from datetime import UTC, datetime

from dataflow.engine.runner import execute_locked
from dataflow.storage.recovery import execution_lease, recover_locked
from dataflow.storage.schedules import ScheduleStore


def execute_due(project, now=None):
    with execution_lease(project):
        recover_locked(project)
        return _due_locked(project, now)


def _due_locked(project, now):
    store = ScheduleStore(project)
    claimed = store.claim_due(now or datetime.now(UTC))
    if not claimed:
        return None
    occurrence, version = claimed
    try:
        run = execute_locked(
            project, version, on_started=lambda run_id: store.link_run(occurrence, run_id)
        )
    except Exception as exc:  # noqa: BLE001 - record scheduling service failure
        store.finish(occurrence, "failed", detail=str(exc))
        return "failed", None, str(exc)
    store.finish(occurrence, run.status, run.run_id, run.error)
    return run.status, run.run_id, run.error
