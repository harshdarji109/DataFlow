"""Atomic exports of completed run snapshots, without touching original sources."""

import csv
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from dataflow.storage.analytics import AnalyticsStore, _insert_rows, quote
from dataflow.storage.metadata import ProjectError, _connect

REVIEW_COLUMNS = (
    "Source row",
    "Step",
    "Code",
    "Reason",
    "Excluded",
    "Column",
    "Related row",
    "Original values",
    "Working values",
)


def atomic_output(destination, write, *, overwrite=False):
    destination = Path(destination).resolve()
    if destination.exists() and not overwrite:
        raise ProjectError(
            "Destination already exists. Choose another file or confirm replacement."
        )
    fd, name = tempfile.mkstemp(
        prefix=".dataflow-", suffix=destination.suffix, dir=destination.parent
    )
    os.close(fd)
    temp = Path(name)
    try:
        write(temp)
        if overwrite:
            os.replace(temp, destination)
        elif os.name == "nt":
            os.rename(temp, destination)  # Windows rename refuses existing destination
        else:
            os.link(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination


def _protect(store, run, destination):
    protect_destination(store.project, destination)
    if run.status != "completed":
        raise ProjectError("Select a completed run.")


def protect_destination(project, destination):
    target = Path(destination).resolve()
    store = AnalyticsStore(project)
    if target == store.path.resolve() or target == project.database_path.resolve():
        raise ProjectError("Choose an export location outside the project databases.")
    if store.path.exists():
        with store.connect() as db:
            for (source_json,) in db.execute("SELECT source_json FROM runs").fetchall():
                if (project.workspace / json.loads(source_json)["path"]).resolve() == target:
                    raise ProjectError("Export cannot replace an original input file.")
    from dataflow.storage.pipelines import PipelineStore
    from dataflow.storage.sources import SourceStore

    sources = SourceStore(project).list_sources()
    sources.extend(v.source_revision for v in PipelineStore(project).list_versions() if v.source_revision)
    if any(source.path.resolve() == target for source in sources):
        raise ProjectError("Export cannot replace a registered input file.")
    from dataflow.storage.workflows import WorkflowStore
    if any((project.workspace / n.params["revision"]["path"]).resolve() == target
           for v in WorkflowStore(project).list_versions() for n in v.nodes if n.kind == "source" and n.params.get("revision")):
        raise ProjectError("Export cannot replace a pinned workflow input file.")
    with _connect(project.database_path, mode="ro") as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='trigger_events'").fetchone() and any((project.workspace / row[0]).resolve() == target for row in db.execute("SELECT path FROM trigger_events")):
            raise ProjectError("Export cannot replace an original automation input file.")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='managed_revisions'").fetchone() and any((project.workspace / row[0]).resolve() == target for row in db.execute("SELECT managed_path FROM managed_revisions")):
            raise ProjectError("Export cannot replace a managed source revision.")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='import_batches'").fetchone():
            for (payload,) in db.execute("SELECT manifest_json FROM import_batches"):
                for entry in json.loads(payload)["inputs"]:
                    if (project.workspace / entry["path"]).resolve() == target:
                        raise ProjectError("Export cannot replace an original bulk input file.")


def _xlsx(path, headers, rows):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("DataFlow")
    from openpyxl.cell import WriteOnlyCell

    def safe_row(values):
        result = []
        for value in values:
            # Excel cannot represent more than 15 significant digits exactly.
            if isinstance(value, Decimal) and len(value.as_tuple().digits) > 15:
                value = str(value)
            if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10**15:
                value = str(value)
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            result.append(cell)
        return result

    sheet.append(safe_row(headers))
    for row in rows:
        sheet.append(safe_row(row))
    workbook.save(path)
    workbook.close()


def validate_parquet_headers(headers):
    seen = {}
    for header in headers:
        key = header.casefold()
        if key in seen:
            raise ProjectError(
                f"Parquet requires case-insensitively unique column names. "
                f"{seen[key]!r} conflicts with {header!r}. Rename a column in the pipeline "
                "or choose CSV or XLSX."
            )
        seen[key] = header


def export_run(store, run_id, destination, *, kind="clean", overwrite=False):
    run = store.get(run_id)
    _protect(store, run, destination)
    suffix = Path(destination).suffix.lower()
    if kind not in ("clean", "review") or suffix not in (".csv", ".xlsx", ".parquet"):
        raise ProjectError("Select CSV, XLSX or Parquet and a supported dataset.")
    headers = run.columns if kind == "clean" else REVIEW_COLUMNS
    if suffix == ".parquet" and kind == "clean":
        validate_parquet_headers(headers)

    def write(path):
        if suffix == ".parquet":
            # DuckDB writes typed Parquet directly; no alternate Python Arrow runtime required.
            from dataflow.storage.analytics import _table

            if kind == "clean":
                query = (
                    "SELECT "
                    + ",".join(f"c{i} AS {quote(c)}" for i, c in enumerate(headers))
                    + f" FROM {_table(run_id)} ORDER BY source_row"
                )
            else:
                query = (
                    "SELECT source_row,step_id,code,reason,excluded,column_name,related_row,original_json,working_json FROM review_events WHERE run_id="
                    + "'"
                    + run_id
                    + "' ORDER BY ordinal"
                )
            with store.connect() as db:
                db.execute(
                    "COPY ("
                    + query
                    + ") TO "
                    + "'"
                    + str(path).replace("'", "''")
                    + "' (FORMAT PARQUET)"
                )
            return
        rows = store.clean(run_id) if kind == "clean" else store.review(run_id)
        if suffix == ".xlsx":
            _xlsx(path, headers, rows)
        else:
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)

    output = atomic_output(destination, write, overwrite=overwrite)
    from dataflow.storage.lineage import record_export

    record_export(store, run_id, kind, output)
    return output


def export_query(project, result, destination, *, overwrite=False):
    """Export the bounded SQL result currently displayed by the workspace."""
    from dataflow.engine.sql_workspace import safe_sql_type

    protect_destination(project, destination)
    suffix = Path(destination).suffix.lower()
    if suffix not in {".csv", ".xlsx", ".parquet"}:
        raise ProjectError("Choose CSV, XLSX or Parquet.")

    def write(path):
        if suffix == ".xlsx":
            _xlsx(path, result.columns, result.rows)
        elif suffix == ".csv":
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(result.columns)
                writer.writerows(result.rows)
        else:
            import duckdb

            validate_parquet_headers(result.columns)
            with duckdb.connect(":memory:") as db:
                fields = ",".join(f"{quote(c)} {safe_sql_type(t)}" for c, t in zip(result.columns, result.types, strict=True))
                db.execute(f"CREATE TABLE query_result ({fields})")
                _insert_rows(db, "query_result", result.rows, len(result.columns), lambda: None)
                db.execute("COPY query_result TO ? (FORMAT PARQUET)", [str(path)])

    return atomic_output(destination, write, overwrite=overwrite)
