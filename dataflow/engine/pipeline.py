"""Phase 13: validate and execute a deterministic, reusable dependency-ordered ETL plan."""

import json
from copy import deepcopy
from dataclasses import dataclass, field
from time import perf_counter

import networkx as nx

from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.rules import duplicates, missing_values, outliers, transformation, validation
from dataflow.engine.rules.common import ReviewEvent, RuleError

RULES = {
    "duplicates": duplicates.apply,
    "missing_values": missing_values.apply,
    "validation": validation.apply,
    "transformation": transformation.apply,
    "outliers": outliers.apply,
}


class PipelineError(ValueError):
    """A pipeline definition or execution failure; no partial result is published."""


class PipelineCancelled(PipelineError):
    """Cooperative cancellation at an extraction or step boundary."""


@dataclass(frozen=True)
class Step:
    step_id: str
    operation: str
    params: dict = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    enabled: bool = True

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or set(value) - {"step_id", "operation", "params", "depends_on", "enabled"}:
            raise PipelineError("Each step must contain only step_id, operation, params, depends_on and enabled.")
        if "step_id" not in value or "operation" not in value:
            raise PipelineError("Each step requires a step_id and an operation.")
        dependencies = value.get("depends_on", ())
        if not isinstance(dependencies, (list, tuple)):
            raise PipelineError("depends_on must be a list of step IDs.")
        return cls(value["step_id"], value["operation"], deepcopy(value.get("params", {})),
                   tuple(dependencies), value.get("enabled", True))

    def to_dict(self):
        return {"step_id": self.step_id, "operation": self.operation, "params": deepcopy(self.params),
                "depends_on": list(self.depends_on), "enabled": self.enabled}


@dataclass(frozen=True)
class StepLog:
    step_id: str
    operation: str
    status: str
    rows_in: int
    rows_out: int
    excluded: int
    flagged: int
    filtered: int
    elapsed_ms: float
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class RowOutcome:
    source_row: int
    status: str
    flagged: bool
    excluded_step: str | None


@dataclass(frozen=True)
class PipelineResult:
    clean: Dataset
    review: tuple[ReviewEvent, ...]
    step_logs: tuple[StepLog, ...]
    outcomes: tuple[RowOutcome, ...]
    quality_comparison: dict | None = None
    field_changes: tuple | None = None

    @property
    def input_count(self):
        return len(self.outcomes)

    @property
    def accepted_count(self):
        return len(self.clean.rows)

    @property
    def excluded_count(self):
        return self.input_count - self.accepted_count

    @property
    def flagged_count(self):
        """Number of distinct rows flagged, including rows excluded by a later step."""
        return sum(outcome.flagged for outcome in self.outcomes)


def order_steps(steps):
    """Stable topological order: ties follow the supplied list order."""
    if not isinstance(steps, (list, tuple)):
        raise PipelineError("Provide an ordered list of steps.")
    normalized = tuple(Step.from_dict({"step_id": step.step_id, "operation": step.operation,
                                      "params": step.params, "depends_on": step.depends_on,
                                      "enabled": step.enabled}) if isinstance(step, Step) else Step.from_dict(step)
                       for step in steps)
    by_id = {}
    for step in normalized:
        if not isinstance(step.step_id, str) or not step.step_id.strip() or step.step_id != step.step_id.strip():
            raise PipelineError("Step IDs must be nonempty strings without surrounding spaces.")
        if step.step_id in by_id:
            raise PipelineError(f"Duplicate step ID '{step.step_id}'.")
        if not isinstance(step.operation, str) or step.operation not in RULES:
            raise PipelineError(f"Step '{step.step_id}' has an unknown operation.")
        if (not isinstance(step.enabled, bool) or not isinstance(step.params, dict)
                or any(not isinstance(key, str) for key in step.params)):
            raise PipelineError(f"Step '{step.step_id}' has invalid enabled or parameter settings.")
        try:
            json.dumps(step.params, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PipelineError(f"Step '{step.step_id}' parameters must be JSON-compatible.") from exc
        if any(not isinstance(dep, str) or not dep for dep in step.depends_on):
            raise PipelineError(f"Step '{step.step_id}' has invalid dependency IDs.")
        if len(set(step.depends_on)) != len(step.depends_on):
            raise PipelineError(f"Step '{step.step_id}' repeats a dependency.")
        by_id[step.step_id] = step
    graph = nx.DiGraph()
    graph.add_nodes_from(by_id)
    for step in normalized:
        for dependency in step.depends_on:
            if dependency not in by_id:
                raise PipelineError(f"Step '{step.step_id}' depends on missing step '{dependency}'.")
            graph.add_edge(dependency, step.step_id)
    if not nx.is_directed_acyclic_graph(graph):
        cycle = nx.find_cycle(graph)
        names = [edge[0] for edge in cycle] + [cycle[-1][1]]
        raise PipelineError("Circular dependency: " + " -> ".join(names))
    positions = {step.step_id: index for index, step in enumerate(normalized)}
    return tuple(by_id[step_id] for step_id in nx.lexicographical_topological_sort(graph, key=positions.get))


def _apply(step, dataset):
    try:
        return RULES[step.operation](dataset, step.params, step.step_id)
    except RuleError as exc:
        raise PipelineError(f"Step '{step.step_id}': {exc}") from exc


def validate_pipeline(dataset, steps):
    """Preflight the entire plan on an empty schema, including renames and derived columns."""
    ordered = order_steps(steps)
    schema = dataset.with_rows(())
    for step in ordered:
        if step.enabled:
            schema = _apply(step, schema).dataset
    return ordered, schema.columns


def _verify_rule(before, result):
    """Enforce one-to-one row lineage and one terminal exclusion per removed row."""
    original = {row.source_row: row for row in before.rows}
    surviving = [row.source_row for row in result.dataset.rows]
    surviving_ids = set(surviving)
    if len(surviving) != len(surviving_ids) or not surviving_ids <= set(original):
        raise PipelineError("Rule changed or duplicated source row identity.")
    if surviving != [row.source_row for row in before.rows if row.source_row in surviving_ids]:
        raise PipelineError("Rule changed source row order.")
    if result.dataset.original_columns != before.original_columns or any(
        row.original != original[row.source_row].original or len(row.values) != len(result.dataset.columns)
        for row in result.dataset.rows
    ):
        raise PipelineError("Rule changed original row values or produced an invalid schema.")
    excluded = [event.source_row for event in result.review if event.excluded]
    if len(excluded) != len(set(excluded)) or set(excluded) != set(original) - surviving_ids:
        raise PipelineError("Rule removed rows without exactly one exclusion reason.")
    for review in result.review:
        if (review.source_row not in original or review.original_values != original[review.source_row].original
                or review.original_columns != before.original_columns):
            raise PipelineError("Review event does not match original row lineage.")


def _check_cancel(is_cancelled):
    if is_cancelled and is_cancelled():
        raise PipelineCancelled("Pipeline cancelled. No completed result was produced.")


def run_pipeline(dataset: Dataset, steps, *, is_cancelled=None, on_step=None, track_changes=False):
    """Return a new in-memory result. All rules are preflighted before any are executed."""
    _check_cancel(is_cancelled)
    if len({row.source_row for row in dataset.rows}) != len(dataset.rows):
        raise PipelineError("Input row identifiers must be unique.")
    ordered, expected_columns = validate_pipeline(dataset, steps)
    working, review, logs = dataset, [], []
    changes = []
    for step in ordered:
        _check_cancel(is_cancelled)
        start = perf_counter()
        rows_in = len(working.rows)
        if step.enabled:
            result = _apply(step, working)
            _verify_rule(working, result)
            if track_changes:
                from dataflow.engine.lineage import field_changes

                changes.extend(field_changes(working, result.dataset, step))
            working = result.dataset
            review.extend(result.review)
            log = StepLog(step.step_id, step.operation, "completed", rows_in, len(working.rows),
                          sum(e.excluded for e in result.review), sum(not e.excluded for e in result.review),
                          sum(e.code == "filtered" for e in result.review), (perf_counter() - start) * 1000, result.notes)
        else:
            log = StepLog(step.step_id, step.operation, "disabled", rows_in, rows_in, 0, 0, 0, 0.0)
        logs.append(log)
        if on_step:
            on_step(log)
    _check_cancel(is_cancelled)
    if working.columns != expected_columns:
        raise PipelineError("Actual output schema differs from the validated pipeline schema.")
    exclusions = {event.source_row: event.step_id for event in review if event.excluded}
    flags = {event.source_row for event in review if not event.excluded}
    outcomes = tuple(RowOutcome(row.source_row, "excluded" if row.source_row in exclusions else "accepted",
                                row.source_row in flags, exclusions.get(row.source_row)) for row in dataset.rows)
    result = PipelineResult(working, tuple(review), tuple(logs), outcomes, field_changes=tuple(changes) if track_changes else None)
    if result.excluded_count != len(exclusions) or result.input_count != result.accepted_count + result.excluded_count:
        raise PipelineError("Final row reconciliation failed.")
    return result


def run_source(source, steps, *, is_cancelled=None, on_step=None):
    """Run against a saved Stage B source using its verified path, options and fingerprint."""
    _check_cancel(is_cancelled)
    dataset = load_dataset(source.path, source.options, expected_fingerprint=source.fingerprint,
                           expected_columns=source.columns, check_cancel=lambda: _check_cancel(is_cancelled))
    result = run_pipeline(dataset, steps, is_cancelled=is_cancelled, on_step=on_step, track_changes=True)
    from dataclasses import replace

    from dataflow.engine.quality_assistant import compare_quality

    _check_cancel(is_cancelled)
    return replace(result, quality_comparison=compare_quality(dataset, result.clean, source.overrides))
