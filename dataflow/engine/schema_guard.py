"""Compare saved source schemas and preflight impacted pipeline versions."""

from dataclasses import asdict, dataclass, replace
from difflib import get_close_matches
from pathlib import Path
from uuid import uuid4

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import PipelineError, Step, validate_pipeline
from dataflow.engine.profiling import profile_records
from dataflow.engine.readers import ReaderError, fingerprint, open_dataset
from dataflow.storage.metadata import _connect
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import execution_lease
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.schema_history import (
    capture_profile,
    inferred_schema,
    record_check,
    record_revision,
)
from dataflow.storage.sources import SourceStore


@dataclass(frozen=True)
class Change:
    kind: str
    column: str
    severity: str
    detail: str


@dataclass(frozen=True)
class Impact:
    version_id: str
    name: str
    binding: str
    compatibility: str
    schedules: int
    detail: str


@dataclass(frozen=True)
class SchemaReport:
    source: object
    candidate: object
    profile: object
    changes: tuple[Change, ...]
    suggestions: dict
    impacts: tuple[Impact, ...]


def compare_columns(old, new):
    removed = [c for c in old if c not in new]
    added = [c for c in new if c not in old]
    changes = [Change("Removed", c, "Breaking", "Saved column is missing.") for c in removed]
    changes.extend(Change("Added", c, "Information", "New column available.") for c in added)
    if [c for c in old if c in new] != [c for c in new if c in old]:
        changes.append(Change("Reordered", "—", "Information", "Existing columns changed order."))
    suggestions = {}
    unused = set(added)
    for column in removed:
        close = get_close_matches(column, [c for c in added if c in unused], n=1, cutoff=0.65)
        position = old.index(column)
        candidate = (
            close[0]
            if close
            else (new[position] if position < len(new) and new[position] in unused else None)
        )
        if candidate:
            suggestions[candidate] = column
            unused.remove(candidate)
            changes.append(
                Change(
                    "Possible rename",
                    column,
                    "Review",
                    f"Confirm whether {candidate} represents {column}.",
                )
            )
    return changes, suggestions


def mapped_steps(steps, columns, mapping):
    """Prepend an explicit rename to adapt old rules while preserving their parameters."""
    if not mapping:
        validate_pipeline(Dataset.from_rows(columns, []), steps)
        return tuple(steps)
    rename = Step(
        "schema-" + uuid4().hex[:12], "transformation", {"mode": "rename", "mapping": mapping}
    )
    adjusted = (
        rename,
        *(
            replace(step, depends_on=(rename.step_id,)) if not step.depends_on else step
            for step in steps
        ),
    )
    validate_pipeline(Dataset.from_rows(columns, []), adjusted)
    return adjusted


def inspect_schema(project, source, path=None, options=None):
    path, options = Path(path or source.path).resolve(), options or source.options
    st_before = path.stat()
    sig_before = (st_before.st_size, st_before.st_mtime_ns)
    before = fingerprint(path)
    with open_dataset(path, options) as (columns, records):
        overrides = {k: v for k, v in source.overrides.items() if k in columns}
        profile = profile_records(columns, records, overrides)
    st_after = path.stat()
    if (st_after.st_size, st_after.st_mtime_ns) != sig_before and fingerprint(path) != before:
        raise ReaderError("Candidate file changed during schema inspection.")
    candidate = replace(
        source, path=path, options=options, fingerprint=before, columns=columns, overrides=overrides
    )
    changes, suggestions = compare_columns(source.columns, columns)
    baseline = inferred_schema(project, source)
    if not baseline and before != source.fingerprint:
        changes.append(
            Change(
                "Type baseline",
                "—",
                "Information",
                "No earlier inferred type profile was captured; showing available header and expected-type checks.",
            )
        )
    for column in profile.columns:
        old = baseline.get(column.name)
        if old and column.suggested_type != old:
            changes.append(
                Change("Inferred type", column.name, "Review", f"{old} → {column.suggested_type}")
            )
        if column.name in overrides and column.invalid:
            changes.append(
                Change(
                    "Expected type",
                    column.name,
                    "Review",
                    f"{column.invalid} values violate {column.selected_type}.",
                )
            )
    if before != source.fingerprint:
        changes.append(
            Change("Content", "—", "Review", "File fingerprint differs from the saved source.")
        )
    schedules = ScheduleStore(project).list()
    impacts = []
    for version in PipelineStore(project).list_versions():
        if version.source_id != source.source_id:
            continue
        binding = "Follow latest" if version.source_revision is None else "Pinned"
        detail = "Candidate schema passes preflight."
        compatible = "Compatible"
        try:
            validate_pipeline(Dataset.from_rows(columns, []), version.steps)
        except PipelineError as exc:
            compatible, detail = "Breaking", str(exc)
            removed = set(source.columns) - set(columns)
            referenced = []
            for step in version.steps:
                if not step.enabled:
                    continue
                references = set(step.params.get("columns") or ())
                references.update(
                    step.params[key]
                    for key in ("column", "left", "right", "other_column")
                    if isinstance(step.params.get(key), str)
                )
                if step.operation == "transformation" and step.params.get("mode") == "rename":
                    references.update(step.params.get("mapping", {}))
                if references & removed:
                    referenced.append(f"{step.step_id} ({', '.join(sorted(references & removed))})")
            if referenced:
                detail += " · Removed column references: " + "; ".join(referenced)
        if version.source_revision:
            pinned = version.input_source(source)
            try:
                available = fingerprint(pinned.path) == pinned.fingerprint
            except (OSError, ReaderError):
                available = False
            binding += " · available" if available else " · changed/missing"
        impacts.append(
            Impact(
                version.version_id,
                f"{version.name} v{version.version_no}",
                binding,
                compatible,
                sum(s.enabled and s.version_id == version.version_id for s in schedules),
                detail,
            )
        )
    from dataflow.engine.workflow import evaluate
    from dataflow.storage.workflows import WorkflowStore
    workflow_schedules = ScheduleStore(project, workflow=True).list()
    for version in WorkflowStore(project).list_versions():
        affected = [n for n in version.nodes if n.kind == "source" and n.params.get("source_id") == source.source_id]
        if not affected:
            continue
        trial = [replace(n, params={k: v for k, v in n.params.items() if k != "revision"}) if n in affected else n for n in version.nodes]
        try:
            evaluate(project, trial, schema_only=True, source_overrides={source.source_id: candidate})
            compatibility, detail = "Compatible", "Candidate passes workflow schema preflight."
        except ValueError as exc:
            compatibility, detail = "Breaking", str(exc)
        binding = "Pinned" if all(n.params.get("revision") for n in affected) else "Follow latest / mixed"
        impacts.append(Impact(version.version_id, f"{version.name} v{version.version_no} (workflow)", binding,
                              compatibility, sum(s.enabled and s.version_id == version.version_id for s in workflow_schedules), detail))
    if before == source.fingerprint and options == source.options and columns == source.columns:
        capture_profile(project, source, profile)
    record_check(project, source, candidate, [asdict(c) for c in changes])
    return SchemaReport(source, candidate, profile, tuple(changes), suggestions, tuple(impacts))


def save_candidate(project, report):
    store = SourceStore(project)
    candidate = report.candidate
    with execution_lease(project), _connect(project.database_path) as db:
        store._verify(db, write=True)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM sources WHERE source_id=?", (report.source.source_id,)
        ).fetchone()
        current = store._decode(row) if row else None
        if current != report.source or fingerprint(candidate.path) != candidate.fingerprint:
            raise ReaderError("Source or candidate changed. Check the schema again.")
        saved = store._save(
            db,
            candidate.path,
            candidate.options,
            candidate.fingerprint,
            candidate.columns,
            source_id=current.source_id,
        )
        record_revision(db, saved, {c.name: c.suggested_type for c in report.profile.columns})
        return saved


def save_mapped_version(project, version_id, source, mapping):
    with execution_lease(project):
        store = PipelineStore(project)
        version = next(
            (
                v
                for v in store.list_versions()
                if v.version_id == version_id and v.source_id == source.source_id
            ),
            None,
        )
        if version is None:
            raise ReaderError("Select an affected saved pipeline version.")
        current = next(
            (s for s in SourceStore(project).list_sources() if s.source_id == source.source_id),
            None,
        )
        if current != source or fingerprint(source.path) != source.fingerprint:
            raise ReaderError("Save the verified candidate source first.")
        steps = mapped_steps(version.steps, source.columns, mapping)
        return store.save(
            version.name,
            source.source_id,
            steps,
            pipeline_id=version.pipeline_id,
            positions=version.positions,
            follow_source=version.source_revision is None,
        )
