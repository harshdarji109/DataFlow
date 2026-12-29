"""Exact-key joins with explicit handling of missing, unmatched and ambiguous keys."""

import json
import sqlite3
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from uuid import uuid4

from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.shared import csv_safe, write_csv_rows
from dataflow.storage.metadata import _connect
from dataflow.storage.recovery import execution_lease
from dataflow.storage.sources import SourceStore, stored_source_path


@dataclass(frozen=True)
class JoinIssue:
    side: str
    row: int
    key: tuple
    reason: str


@dataclass(frozen=True)
class JoinResult:
    dataset: Dataset
    issues: tuple[JoinIssue, ...]
    matched: int


def join_datasets(left, right, left_keys, right_keys, mode="left"):
    if mode not in ("left", "inner", "right", "full"):
        raise ValueError("Choose an inner, left, right or full join.")
    if (
        not left_keys
        or len(left_keys) != len(right_keys)
        or len(set(left_keys)) != len(left_keys)
        or len(set(right_keys)) != len(right_keys)
    ):
        raise ValueError("Select corresponding, unique join key columns.")
    if set(left_keys) - set(left.columns) or set(right_keys) - set(right.columns):
        raise ValueError("Join keys must be present in their respective datasets.")
    issues = []

    def index(dataset, keys, side):
        indices = [dataset.columns.index(k) for k in keys]
        groups = defaultdict(list)
        for row in dataset.rows:
            key = tuple(row.values[i] for i in indices)
            if any(v is None or not str(v).strip() for v in key):
                issues.append(JoinIssue(side, row.source_row, key, "missing key"))
            else:
                groups[key].append(row)
        return groups

    lmap, rmap = index(left, left_keys, "left"), index(right, right_keys, "right")
    columns = list(left.columns)

    def unique(name):
        candidate = name
        i = 2
        while candidate in columns:
            candidate = f"{name} ({i})"
            i += 1
        columns.append(candidate)

    for col in right.columns:
        unique(f"Right: {col}")
    unique("Left source row")
    unique("Right source row")
    rows = []
    matched = 0

    def add(lrow, rrow):
        rows.append(
            (lrow.values if lrow else (None,) * len(left.columns))
            + (rrow.values if rrow else (None,) * len(right.columns))
            + (str(lrow.source_row) if lrow else None, str(rrow.source_row) if rrow else None)
        )

    for key in dict.fromkeys((*lmap, *rmap)):
        ls, rs = lmap.get(key, []), rmap.get(key, [])
        if len(ls) > 1 or len(rs) > 1:
            for side, group in (("left", ls), ("right", rs)):
                for row in group:
                    issues.append(JoinIssue(side, row.source_row, key, "ambiguous duplicate key"))
            continue  # no silent Cartesian multiplication or arbitrary winner
        if ls and rs:
            add(ls[0], rs[0])
            matched += 1
        elif ls:
            issues.append(JoinIssue("left", ls[0].source_row, key, "unmatched key"))
            if mode in ("left", "full"):
                add(ls[0], None)
        elif rs:
            issues.append(JoinIssue("right", rs[0].source_row, key, "unmatched key"))
            if mode in ("right", "full"):
                add(None, rs[0])
    # Missing keys are explicitly unmatchable; outer joins retain their source row.
    by_row = {
        "left": {r.source_row: r for r in left.rows},
        "right": {r.source_row: r for r in right.rows},
    }
    for issue in issues:
        if issue.reason == "missing key":
            row = by_row[issue.side][issue.row]
            if issue.side == "left" and mode in ("left", "full"):
                add(row, None)
            elif issue.side == "right" and mode in ("right", "full"):
                add(None, row)
    return JoinResult(Dataset.from_rows(columns, rows), tuple(issues), matched)


def join_sources(left, right, left_keys, right_keys, mode):
    def load(source):
        return load_dataset(
            source.path,
            source.options,
            expected_fingerprint=source.fingerprint,
            expected_columns=source.columns,
        )

    return join_datasets(load(left), load(right), left_keys, right_keys, mode)


def save_join(project, result, left, right, left_keys, right_keys, mode):
    """Publish a uniquely named derived CSV and audit manifest; originals stay untouched."""
    folder = project.workspace / "joins"
    token = uuid4().hex
    if sys.platform == "win32":
        # Leave space for both outputs on Windows installations with legacy path limits.
        fixed_length = len(str(folder / "join-.json").encode("utf-16-le")) // 2
        available = 259 - fixed_length
        if available < 12:
            raise ValueError(
                "The workspace path is too long for the joined files. Move the workspace "
                "to a shorter path, reopen it, and try again."
            )
        token = token[:available]
    name = "join-" + token
    path, manifest = folder / (name + ".csv"), folder / (name + ".json")
    if folder.resolve().parent != project.workspace.resolve():
        raise ValueError("Join output directory is outside the project workspace.")
    store = SourceStore(project)
    safe_columns = tuple(csv_safe(c) for c in result.dataset.columns)
    with execution_lease(project):
        with _connect(project.database_path, mode="ro") as db:
            store._verify(db, write=True)
        current = {s.source_id: s for s in store.list_sources()}
        for source in (left, right):
            if current.get(source.source_id) != source:
                raise ValueError("A saved source changed after the join preview. Recompute the join.")
            if fingerprint(source.path) != source.fingerprint:
                raise ValueError("An input changed after the join preview. Recompute the join.")
        folder.mkdir(exist_ok=True)
        created = []
        try:
            with path.open("x", encoding="utf-8-sig", newline="") as file:
                created.append(path)
                write_csv_rows(file, safe_columns, (row.values for row in result.dataset.rows))
            with manifest.open("x", encoding="utf-8") as file:
                created.append(manifest)
                json.dump(
                    {
                        "left": stored_source_path(project.workspace, left.path),
                        "right": stored_source_path(project.workspace, right.path),
                        "left_fingerprint": left.fingerprint,
                        "right_fingerprint": right.fingerprint,
                        "left_source_id": left.source_id,
                        "right_source_id": right.source_id,
                        "left_options": left.options.to_dict(),
                        "right_options": right.options.to_dict(),
                        "left_keys": left_keys,
                        "right_keys": right_keys,
                        "mode": mode,
                        "matched": result.matched,
                        "output_rows": len(result.dataset.rows),
                        "issues": [asdict(i) for i in result.issues],
                    },
                    file,
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            from dataflow.storage.lineage import record_join

            with _connect(project.database_path) as db:
                store._verify(db, write=True)
                db.execute("BEGIN IMMEDIATE")
                output = store._save(
                    db, path.resolve(), ReadOptions(), fingerprint(path), safe_columns
                )
                record_join(db, project, output, result, left, right)
            return output, manifest
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            for file in created:
                file.unlink(missing_ok=True)
            raise
