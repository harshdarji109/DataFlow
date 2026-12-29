"""Field-level processing events and traceable row lineage."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class FieldChange:
    source_row: int
    step_id: str
    kind: str
    column: str
    inputs: tuple[str, ...]
    before: object
    after: object


def _value(value):
    return {"type": type(value).__name__, "value": value}


def field_changes(before, after, step):
    if step.operation not in ("transformation", "missing_values"):
        return ()
    old = {row.source_row: row for row in before.rows}
    renamed = (
        step.params.get("mapping", {})
        if step.operation == "transformation" and step.params.get("mode") == "rename"
        else {}
    )
    inverse = {new: previous for previous, new in renamed.items()}
    derived = step.params.get("new_column") if step.params.get("mode") == "derive" else None
    events = []
    for row in after.rows:
        prior = dict(zip(before.columns, old[row.source_row].values, strict=True))
        current = dict(zip(after.columns, row.values, strict=True))
        for column, value in current.items():
            previous = inverse.get(column, column)
            if previous != column and previous in prior:
                events.append(
                    FieldChange(
                        row.source_row,
                        step.step_id,
                        "Renamed",
                        column,
                        (previous,),
                        _value(prior[previous]),
                        _value(value),
                    )
                )
            elif column not in prior:
                inputs = (
                    tuple(step.params[k] for k in ("left", "right") if k in step.params)
                    if column == derived
                    else ()
                )
                events.append(
                    FieldChange(
                        row.source_row,
                        step.step_id,
                        "Derived",
                        column,
                        inputs,
                        {
                            "operands": {name: _value(prior[name]) for name in inputs},
                            "constant": step.params.get("constant"),
                            "operator": step.params.get("operator"),
                            "factor": step.params.get("factor", "1"),
                        },
                        _value(value),
                    )
                )
            elif type(prior[column]) is not type(value) or prior[column] != value:
                events.append(
                    FieldChange(
                        row.source_row,
                        step.step_id,
                        "Modified",
                        column,
                        (column,),
                        _value(prior[column]),
                        _value(value),
                    )
                )
        for column, value in prior.items():
            if column not in current and column not in renamed:
                events.append(
                    FieldChange(
                        row.source_row,
                        step.step_id,
                        "Removed",
                        column,
                        (column,),
                        _value(value),
                        None,
                    )
                )
    return tuple(events)


@dataclass(frozen=True)
class Origin:
    path: str
    fingerprint: str
    section: str
    row: int
    relation: str


@dataclass(frozen=True)
class Trace:
    run_id: str
    source: dict
    version: dict
    row: int
    status: str
    clean: dict | None
    origins: tuple[Origin, ...]
    changes: tuple[tuple, ...]
    review: tuple[tuple, ...]
    steps: tuple[tuple, ...]
    exports: tuple[tuple, ...]
    detailed: bool


def trace_run(project, run_id, row_number):
    from dataflow.storage.analytics import AnalyticsStore, _table
    from dataflow.storage.lineage import resolve_origins
    from dataflow.storage.metadata import ProjectError

    store = AnalyticsStore(project)
    run = store.get(run_id)
    if run.status != "completed" or row_number < 1:
        raise ProjectError("Select a completed run and a positive source row number.")
    with store.connect() as db:
        version, source = db.execute(
            "SELECT version_json,source_json FROM runs WHERE run_id=?", [run_id]
        ).fetchone()
        version, source = json.loads(version), json.loads(source)
        outcome = db.execute(
            "SELECT status FROM row_outcomes WHERE run_id=? AND source_row=?", [run_id, row_number]
        ).fetchone()
        if outcome is None:
            raise ProjectError("This source row is not recorded in the selected run.")
        row = db.execute(
            "SELECT "
            + ",".join(f"c{i}" for i in range(len(run.columns)))
            + f" FROM {_table(run_id)} WHERE source_row=?",
            [row_number],
        ).fetchone()
        detailed = bool(
            db.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name='lineage_runs'"
            ).fetchone()
            and db.execute("SELECT 1 FROM lineage_runs WHERE run_id=?", [run_id]).fetchone()
        )
        changes = (
            db.execute(
                "SELECT step_id,kind,column_name,inputs_json,before_json,after_json FROM field_changes WHERE run_id=? AND source_row=? ORDER BY ordinal",
                [run_id, row_number],
            ).fetchall()
            if detailed
            else []
        )
        exports = (
            db.execute(
                "SELECT kind,path,created_at FROM lineage_exports WHERE run_id=? ORDER BY created_at",
                [run_id],
            ).fetchall()
            if db.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name='lineage_exports'"
            ).fetchone()
            else []
        )
        review = db.execute(
            "SELECT source_row,step_id,code,reason,excluded,column_name,related_row,original_json,working_json FROM review_events WHERE run_id=? AND source_row=? ORDER BY ordinal",
            [run_id, row_number],
        ).fetchall()
    origins = resolve_origins(project, source, row_number)
    return Trace(
        run_id,
        source,
        version,
        row_number,
        outcome[0],
        dict(zip(run.columns, row, strict=True)) if row is not None else None,
        tuple(origins),
        tuple(changes),
        tuple(review),
        tuple(store.logs(run_id)),
        tuple(exports),
        detailed,
    )


def find_run_rows(project, run_id, query, value=None, *, column=None, limit=1000):
    """Find matching source row numbers in clean results and review records."""
    from dataflow.storage.analytics import AnalyticsStore, _table
    from dataflow.storage.metadata import ProjectError

    if isinstance(query, tuple) and len(query) == 2 and value is None and column is None:
        search_col, search_val = query
    elif value is not None:
        search_col, search_val = query, value
    elif column is not None:
        search_col, search_val = column, query
    else:
        search_col, search_val = None, query

    target = "" if search_val is None else str(search_val)
    store = AnalyticsStore(project)
    run = store.get(run_id)
    if run.status != "completed":
        raise ProjectError("Select a completed run.")
    if search_col is not None:
        if search_col not in run.columns:
            raise ProjectError("Select a column from the completed run.")
        index = run.columns.index(search_col)
        sql = f"SELECT source_row FROM {_table(run_id)} WHERE CAST(c{index} AS VARCHAR)=? ORDER BY source_row"
        params = [target]
    else:
        if not run.columns:
            return []
        predicate = " OR ".join(f"CAST(c{i} AS VARCHAR)=?" for i in range(len(run.columns)))
        sql = f"SELECT source_row FROM {_table(run_id)} WHERE {predicate} ORDER BY source_row"
        params = [target] * len(run.columns)

    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    with store.connect() as db:
        rows = db.execute(sql, params).fetchall()
    matches = {r[0] for r in rows}
    for review in store.review(run_id):
        original = json.loads(review[7])
        if search_col is not None:
            if str(original.get(search_col, "")) == target:
                matches.add(review[0])
        elif any(str(v) == target for v in original.values()):
            matches.add(review[0])
    ordered = sorted(matches)
    return ordered[:limit] if limit is not None else ordered


def trace_export(project, trace, destination, *, overwrite=False):
    from dataflow.engine.sql_workspace import QueryResult
    from dataflow.reports.exporters import export_query

    rows = [("Origin", o.path, str(o.row), o.relation, o.fingerprint) for o in trace.origins]
    rows += [("Change", c[0], c[2], str(c[4]), str(c[5])) for c in trace.changes]
    rows += [("Review", r[1], str(r[0]), r[2], r[3]) for r in trace.review]
    rows += [("Export", e[0], e[1], e[2], "") for e in trace.exports]
    return export_query(
        project,
        QueryResult(
            ("Type", "Source / step", "Row / column", "Before / relation", "After / details"),
            ("VARCHAR",) * 5,
            tuple(rows),
            False,
            0,
        ),
        destination,
        overwrite=overwrite,
    )
