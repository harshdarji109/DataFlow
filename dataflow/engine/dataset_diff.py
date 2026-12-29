"""Compare managed source revisions and completed run snapshots."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass

from dataflow.engine.dataset import load_dataset
from dataflow.engine.profiling import profile_records
from dataflow.engine.quality_assistant import quality_score
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectError
from dataflow.storage.source_revisions import RevisionStore


@dataclass(frozen=True)
class VersionChoice:
    kind: str
    identifier: str
    title: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class Difference:
    status: str
    key: str
    before: dict | None
    after: dict | None
    changed: tuple[str, ...]
    detail: str = ""


@dataclass(frozen=True)
class Comparison:
    before_count: int
    after_count: int
    added_columns: tuple[str, ...]
    removed_columns: tuple[str, ...]
    reordered: bool
    counts: dict
    differences: tuple[Difference, ...]
    quality: dict


def choices(project):
    revisions = [
        VersionChoice(
            "revision",
            r.revision_id,
            f"{r.original_path} · {r.captured_at} · {r.revision_id[:8]}",
            r.source.columns,
        )
        for r in RevisionStore(project).list()
    ]
    runs = [
        VersionChoice("run", r.run_id, f"{r.name} v{r.version_no} · {r.started_at}", r.columns)
        for r in AnalyticsStore(project).list_runs(status="completed")
    ]
    return revisions + runs


def _load(project, choice):
    if choice.kind == "revision":
        source = RevisionStore(project).get(choice.identifier).source
        dataset = load_dataset(
            source.path,
            source.options,
            expected_fingerprint=source.fingerprint,
            expected_columns=source.columns,
        )
        columns, rows = dataset.columns, [r.values for r in dataset.rows]
    elif choice.kind == "run":
        store = AnalyticsStore(project)
        run = store.get(choice.identifier)
        columns, rows = run.columns, store.clean(run.run_id)
    else:
        raise ProjectError("Select a managed revision or completed run.")
    return columns, [tuple(None if v is None or v == "" else str(v) for v in row) for row in rows]


def compare(project, old, new, key=None):
    old_columns, old_rows = _load(project, old)
    new_columns, new_rows = _load(project, new)
    union = tuple(dict.fromkeys((*old_columns, *new_columns)))
    added = tuple(c for c in new_columns if c not in old_columns)
    removed = tuple(c for c in old_columns if c not in new_columns)
    reordered = tuple(c for c in old_columns if c in new_columns) != tuple(
        c for c in new_columns if c in old_columns
    )
    before = [dict(zip(old_columns, row, strict=True)) for row in old_rows]
    after = [dict(zip(new_columns, row, strict=True)) for row in new_rows]
    differences, counts = [], Counter()

    def event(status, identity, a=None, b=None, changed=(), detail=""):
        counts[status] += 1
        if status != "Unchanged":
            differences.append(Difference(status, identity, a, b, tuple(changed), detail))

    if key:
        if key not in old_columns or key not in new_columns:
            raise ProjectError("Comparison key must exist in both versions.")
        left, right = defaultdict(list), defaultdict(list)
        for rows, groups in ((before, left), (after, right)):
            for row in rows:
                value = row[key]
                groups[value if value is not None and value.strip() else None].append(row)
        for value in dict.fromkeys((*left, *right)):
            a, b = left[value], right[value]
            if value is None or len(a) > 1 or len(b) > 1:
                event(
                    "Ambiguous",
                    str(value or "(blank)"),
                    a[0] if a else None,
                    b[0] if b else None,
                    detail=f"{len(a)} before, {len(b)} after; blank or repeated key.",
                )
            elif not a:
                event("Added", value, b=b[0])
            elif not b:
                event("Removed", value, a=a[0])
            else:
                changed = tuple(
                    c for c in union if (c in a[0]) != (c in b[0]) or a[0].get(c) != b[0].get(c)
                )
                event("Modified" if changed else "Unchanged", value, a[0], b[0], changed)
    else:

        def signature(row):
            return tuple((c in row, row.get(c)) for c in union)

        a_counts, b_counts = Counter(map(signature, before)), Counter(map(signature, after))
        for signature_value in dict.fromkeys((*a_counts, *b_counts)):
            a, b = a_counts[signature_value], b_counts[signature_value]
            row = {c: v for c, (present, v) in zip(union, signature_value, strict=True) if present}
            counts["Unchanged"] += min(a, b)
            for _ in range(max(a - b, 0)):
                event("Removed", "Exact row", a=row)
            for _ in range(max(b - a, 0)):
                event("Added", "Exact row", b=row)
    quality = {
        "before": quality_score(profile_records(old_columns, old_rows)),
        "after": quality_score(profile_records(new_columns, new_rows)),
    }
    return Comparison(
        len(before),
        len(after),
        added,
        removed,
        reordered,
        dict(counts),
        tuple(differences),
        quality,
    )


def as_query_result(comparison):
    from dataflow.engine.sql_workspace import QueryResult

    columns = ("Status", "Key", "Changed columns", "Before", "After", "Details")
    rows = [
        (
            d.status,
            d.key,
            ", ".join(d.changed),
            json.dumps(d.before, ensure_ascii=False),
            json.dumps(d.after, ensure_ascii=False),
            d.detail,
        )
        for d in comparison.differences
    ]
    return QueryResult(columns, ("VARCHAR",) * len(columns), tuple(rows), False, 0)
