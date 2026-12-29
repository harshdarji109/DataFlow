"""Persist a run lifecycle around the Stage C engine, independent of Qt."""

from dataflow.engine.pipeline import PipelineCancelled, run_source
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectError
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import execution_lease, recover_locked
from dataflow.storage.sources import SourceStore


def execute(project, version_id, *, is_cancelled=None, on_step=None, on_started=None,
            on_publishing=None):
    with execution_lease(project):
        recover_locked(project)
        return execute_locked(
            project, version_id, is_cancelled=is_cancelled, on_step=on_step, on_started=on_started,
            on_publishing=on_publishing,
        )


def execute_locked(project, version_id, *, is_cancelled=None, on_step=None, on_started=None,
                   on_publishing=None, source_override=None, on_error=None):
    version = next(
        (v for v in PipelineStore(project).list_versions() if v.version_id == version_id), None
    )
    if version is None:
        raise ProjectError("Save the pipeline version before running it.")
    registered = next(
        (s for s in SourceStore(project).list_sources() if s.source_id == version.source_id), None
    )
    source = source_override or version.input_source(registered)
    if source is None:
        raise ProjectError("The saved pipeline source is unavailable.")
    store = AnalyticsStore(project)
    run_id = store.start(version, source)
    logs = []

    def progress(log):
        logs.append(log)
        if on_step:
            on_step(log)

    try:
        if on_started:
            on_started(run_id)
        result = run_source(source, version.steps, is_cancelled=is_cancelled, on_step=progress)
        if is_cancelled and is_cancelled():
            raise PipelineCancelled("Cancelled before publishing results.")
        if on_publishing:
            on_publishing()
        store.complete(run_id, result, is_cancelled=is_cancelled)
    except PipelineCancelled as exc:
        if callable(on_error):
            on_error(exc)
        store.fail(run_id, "cancelled", str(exc), logs)
    except Exception as exc:  # noqa: BLE001 - record unsuccessful executions at service boundary
        if callable(on_error):
            on_error(exc)
        store.fail(run_id, "failed", str(exc), logs)
    return store.get(run_id)
