"""Atomic exports of completed run snapshots, without touching original sources."""

import json
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from dataflow.shared import atomic_write_file, write_csv_rows
from dataflow.storage.analytics import AnalyticsStore, _insert_rows, quote
from dataflow.storage.db_utils import sqlite_table_exists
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
    return atomic_write_file(
        destination,
        write,
        overwrite=overwrite,
        error_cls=ProjectError,
        exists_message="Destination already exists. Choose another file or confirm replacement.",
    )


def _protect(store, run, destination, *, db=None):
    protect_destination(store.project, destination, db=db)
    if run.status != "completed":
        raise ProjectError("Select a completed run.")


def protect_destination(project, destination, *, db=None):
    target = Path(destination).resolve()
    store = AnalyticsStore(project)
    if target == store.path.resolve() or target == project.database_path.resolve():
        raise ProjectError("Choose an export location outside the project databases.")
    if db is not None:
        for (source_json,) in db.execute("SELECT source_json FROM runs").fetchall():
            if (project.workspace / json.loads(source_json)["path"]).resolve() == target:
                raise ProjectError("Export cannot replace an original input file.")
    elif store.path.exists():
        with store.connect() as conn:
            for (source_json,) in conn.execute("SELECT source_json FROM runs").fetchall():
                if (project.workspace / json.loads(source_json)["path"]).resolve() == target:
                    raise ProjectError("Export cannot replace an original input file.")
    from dataflow.storage.pipelines import PipelineStore
    from dataflow.storage.sources import SourceStore

    sources = SourceStore(project).list_sources()
    sources.extend(
        v.source_revision for v in PipelineStore(project).list_versions() if v.source_revision
    )
    if any(source.path.resolve() == target for source in sources):
        raise ProjectError("Export cannot replace a registered input file.")
    from dataflow.storage.workflows import WorkflowStore

    if any(
        (project.workspace / n.params["revision"]["path"]).resolve() == target
        for v in WorkflowStore(project).list_versions()
        for n in v.nodes
        if n.kind == "source" and n.params.get("revision")
    ):
        raise ProjectError("Export cannot replace a pinned workflow input file.")
    with _connect(project.database_path, mode="ro") as meta_db:
        if sqlite_table_exists(meta_db, "trigger_events") and any(
            (project.workspace / row[0]).resolve() == target
            for row in meta_db.execute("SELECT path FROM trigger_events")
        ):
            raise ProjectError("Export cannot replace an original automation input file.")
        if sqlite_table_exists(meta_db, "managed_revisions") and any(
            (project.workspace / row[0]).resolve() == target
            for row in meta_db.execute("SELECT managed_path FROM managed_revisions")
        ):
            raise ProjectError("Export cannot replace a managed source revision.")
        if sqlite_table_exists(meta_db, "import_batches"):
            for (payload,) in meta_db.execute("SELECT manifest_json FROM import_batches"):
                for entry in json.loads(payload)["inputs"]:
                    if (project.workspace / entry["path"]).resolve() == target:
                        raise ProjectError("Export cannot replace an original bulk input file.")


def _xlsx(path, headers, rows, *, batched=False):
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
    if batched:
        for batch in rows:
            for row in batch:
                sheet.append(safe_row(row))
    else:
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

            table_name = _table(run_id)
            if kind == "clean":
                query = (
                    "SELECT "
                    + ",".join(f"c{i} AS {quote(c)}" for i, c in enumerate(headers))
                    + f" FROM {table_name} ORDER BY source_row"
                )
                params = [str(path)]
            else:
                query = (
                    "SELECT source_row,step_id,code,reason,excluded,column_name,related_row,"
                    "original_json,working_json FROM review_events WHERE run_id=? ORDER BY ordinal"
                )
                params = [run_id, str(path)]
            with store.connect() as db:
                db.execute(f"COPY ({query}) TO ? (FORMAT PARQUET)", params)
            return

        stream_ctx = (
            store.stream_clean(run_id, batch_size=4096)
            if kind == "clean"
            else store.stream_review(run_id, batch_size=4096)
        )
        with stream_ctx as (stream_headers, batches):
            if suffix == ".xlsx":
                _xlsx(path, stream_headers, batches, batched=True)
            else:
                def _iter_rows():
                    for batch in batches:
                        yield from batch

                write_csv_rows(path, stream_headers, _iter_rows())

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
            write_csv_rows(path, result.columns, result.rows)
        else:
            import duckdb

            validate_parquet_headers(result.columns)
            with duckdb.connect(
                ":memory:",
                config={
                    "allow_unsigned_extensions": "false",
                    "autoinstall_known_extensions": "false",
                    "autoload_known_extensions": "false",
                    "memory_limit": "256MB",
                    "threads": "2",
                    "max_temp_directory_size": "0B",
                },
            ) as db:
                db.execute("SET lock_configuration=true")
                fields = ",".join(
                    f"{quote(c)} {safe_sql_type(t)}"
                    for c, t in zip(result.columns, result.types, strict=True)
                )
                db.execute(f"CREATE TABLE query_result ({fields})")
                _insert_rows(db, "query_result", result.rows, len(result.columns), lambda: None)
                db.execute("COPY query_result TO ? (FORMAT PARQUET)", [str(path)])

    return atomic_output(destination, write, overwrite=overwrite)
