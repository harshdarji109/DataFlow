"""Atomic exports of completed run snapshots, without touching original sources."""

import csv
import os
import tempfile
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from dataflow.storage.analytics import quote
from dataflow.storage.metadata import ProjectError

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
    target = Path(destination).resolve()
    if target == store.path.resolve() or target == store.project.database_path.resolve():
        raise ProjectError("Choose an export location outside the project databases.")
    with store.connect() as db:
        import json

        for (source_json,) in db.execute("SELECT source_json FROM runs").fetchall():
            if (store.project.workspace / json.loads(source_json)["path"]).resolve() == target:
                raise ProjectError("Export cannot replace an original input file.")
    from dataflow.storage.sources import SourceStore

    if any(source.path.resolve() == target for source in SourceStore(store.project).list_sources()):
        raise ProjectError("Export cannot replace a registered input file.")
    if run.status != "completed":
        raise ProjectError("Select a completed run.")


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

    return atomic_output(destination, write, overwrite=overwrite)
