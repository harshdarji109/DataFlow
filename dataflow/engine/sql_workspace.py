"""Bounded, read-only SQL over selected project data in an isolated DuckDB session."""

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from threading import Event, Thread
from time import monotonic

import duckdb

from dataflow.engine.readers import ReaderError, fingerprint, open_dataset
from dataflow.storage.analytics import AnalyticsStore, _insert_rows, quote
from dataflow.storage.metadata import ProjectError
from dataflow.storage.queries import QueryStore
from dataflow.storage.sources import SourceStore

RESULT_LIMIT = 10000
INPUT_CELL_LIMIT = 2000000
RESULT_CELL_LIMIT = 200000
QUERY_TIMEOUT = 30


class QueryError(ValueError):
    pass


class QueryCancelled(QueryError):
    pass


@dataclass(frozen=True)
class QueryDataset:
    kind: str
    identifier: str
    title: str
    alias: str
    columns: tuple[str, ...]
    types: tuple[str, ...]

    @property
    def key(self):
        return self.kind, self.identifier


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    types: tuple[str, ...]
    rows: tuple[tuple, ...]
    truncated: bool
    elapsed: float


def unique_headers(names):
    result, used = [], set()
    for name in names:
        base = str(name) or "Column"
        candidate, number = base, 2
        while candidate.casefold() in used:
            candidate = f"{base}_{number}"
            number += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return tuple(result)


def _alias(kind, identifier):
    if not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise QueryError("Invalid saved dataset identifier.")
    return f"{kind}_{identifier}"


def query_datasets(project):
    sources = SourceStore(project).list_sources()
    runs = AnalyticsStore(project).list_runs(status="completed")
    return [
        QueryDataset(
            "source",
            s.source_id,
            s.title,
            _alias("source", s.source_id),
            unique_headers(s.columns),
            ("VARCHAR",) * len(s.columns),
        )
        for s in sources
    ] + [
        QueryDataset(
            "run",
            r.run_id,
            f"{r.name} v{r.version_no} · {r.started_at}",
            _alias("run", r.run_id),
            unique_headers(r.columns),
            r.types,
        )
        for r in runs
    ]


def safe_sql_type(value):
    value = str(value).upper()
    if value in {
        "VARCHAR",
        "DATE",
        "BOOLEAN",
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "TIME",
        "TIMESTAMP",
        "TIMESTAMP WITH TIME ZONE",
    }:
        return value
    match = re.fullmatch(r"DECIMAL\((\d+),(\d+)\)", value)
    if match:
        precision, scale = map(int, match.groups())
        if 1 <= precision <= 38 and 0 <= scale <= precision:
            return f"DECIMAL({precision},{scale})"
    return "VARCHAR"


def _scalar(value):
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, (datetime, time)) and value.tzinfo is not None:
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, float, Decimal, date, time)):
        return value
    return str(value)


def run_query(project, selection, sql, *, cancel=None, timeout=QUERY_TIMEOUT):
    """No user SQL reaches the project databases or file-reading connections."""
    sql = sql.strip()
    if not sql or len(sql) > 20000:
        raise QueryError("Enter one SQL query of up to 20,000 characters.")
    started = monotonic()
    deadline = started + timeout
    stop = Event()
    timed_out = Event()
    cancelled = Event()

    def checkpoint():
        if cancelled.is_set() or (cancel and cancel()):
            raise QueryCancelled("Query cancelled.")
        if timed_out.is_set() or monotonic() >= deadline:
            raise QueryError(f"Query exceeded the {timeout:g}-second time limit.")

    with duckdb.connect(
        ":memory:",
        config={
            "enable_external_access": "false",
            "allow_unsigned_extensions": "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            "memory_limit": "256MB",
            "threads": "2",
            "max_temp_directory_size": "0B",
        },
    ) as db:
        db.execute("SET lock_configuration=true")
        try:
            statements = db.extract_statements(sql)
        except duckdb.Error as exc:
            raise QueryError(str(exc)) from exc
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise QueryError("Only one read-only SELECT or WITH query is supported.")

        def monitor():
            while not stop.wait(0.05):
                if cancel and cancel():
                    cancelled.set()
                elif monotonic() >= deadline:
                    timed_out.set()
                else:
                    continue
                db.interrupt()
                return

        watcher = Thread(target=monitor, daemon=True)
        watcher.start()
        try:
            available = {d.key: d for d in query_datasets(project)}
            if len(set(selection)) != len(selection) or any(
                key not in available for key in selection
            ):
                raise QueryError("Select available saved sources or completed runs.")
            sources = {s.source_id: s for s in SourceStore(project).list_sources()}
            analytics = AnalyticsStore(project)
            cells = 0

            def checked_rows(rows, width):
                nonlocal cells
                for row in rows:
                    cells += width
                    if cells > INPUT_CELL_LIMIT:
                        raise QueryError(
                            "Selected data exceeds the SQL workspace input limit of two million cells."
                        )
                    if cells % 1024 < width:
                        checkpoint()
                    yield row

            for key in selection:
                checkpoint()
                dataset = available[key]
                headers = dataset.columns
                table = quote(dataset.alias)
                definitions = ", ".join(
                    f"{quote(c)} {safe_sql_type(t)}"
                    for c, t in zip(headers, dataset.types, strict=True)
                )
                db.execute(f"CREATE TABLE {table} ({definitions})")
                if dataset.kind == "source":
                    source = sources[dataset.identifier]
                    if fingerprint(source.path) != source.fingerprint:
                        raise ReaderError(f"{source.title} changed. Preview and save it again.")
                    with open_dataset(source.path, source.options) as (columns, rows):
                        if columns != source.columns:
                            raise ReaderError(f"{source.title} columns changed.")
                        _insert_rows(
                            db, table, checked_rows(rows, len(headers)), len(headers), checkpoint
                        )
                    if fingerprint(source.path) != source.fingerprint:
                        raise ReaderError(f"{source.title} changed during reading.")
                else:
                    run = analytics.get(dataset.identifier)
                    with analytics.connect() as original:
                        cursor = original.execute(analytics.clean_query(run))

                        def records(cursor=cursor):
                            while batch := cursor.fetchmany(1024):
                                yield from batch

                        _insert_rows(
                            db,
                            table,
                            checked_rows(records(), len(headers)),
                            len(headers),
                            checkpoint,
                        )
            checkpoint()
            cursor = db.execute(sql)
            headers = unique_headers(column[0] for column in cursor.description)
            types = tuple(safe_sql_type(column[1]) for column in cursor.description)
            limit = min(RESULT_LIMIT, max(1, RESULT_CELL_LIMIT // len(headers)))
            rows = cursor.fetchmany(limit + 1)
            checkpoint()
            return QueryResult(
                headers,
                types,
                tuple(tuple(_scalar(v) for v in row) for row in rows[:limit]),
                len(rows) > limit,
                monotonic() - started,
            )
        except duckdb.Error as exc:
            checkpoint()
            raise QueryError(str(exc)) from exc
        finally:
            stop.set()
            watcher.join()


def execute_query(project, selection, sql, *, cancel=None):
    store = QueryStore(project)
    try:
        result = run_query(project, selection, sql, cancel=cancel)
    except (QueryError, ReaderError, ProjectError, OSError, duckdb.Error) as exc:
        status = "cancelled" if isinstance(exc, QueryCancelled) else "failed"
        store.record(sql, selection, status, str(exc)[:1000])
        raise
    store.record(sql, selection, "completed")
    return result
