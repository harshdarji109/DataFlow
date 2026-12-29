"""Project-scoped DuckDB run snapshots. Completed results are committed atomically."""

import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from itertools import islice
from uuid import uuid4

import duckdb

from dataflow.engine.pipeline import PipelineCancelled
from dataflow.engine.rules.common import missing
from dataflow.storage.db_utils import duckdb_table_exists, ensure_duckdb_migrations
from dataflow.storage.metadata import ProjectError, _connect, _now
from dataflow.storage.sources import SourceStore, stored_source_path

REVIEW_HEADERS = (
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

_DUCKDB_INDEX_STATEMENTS = (
    ("run_logs", "CREATE INDEX IF NOT EXISTS idx_run_logs_run_ord ON run_logs(run_id, ordinal)"),
    (
        "review_events",
        "CREATE INDEX IF NOT EXISTS idx_review_events_run_ord ON review_events(run_id, ordinal)",
    ),
    (
        "row_outcomes",
        "CREATE INDEX IF NOT EXISTS idx_row_outcomes_run_row ON row_outcomes(run_id, source_row)",
    ),
    (
        "quality_columns",
        "CREATE INDEX IF NOT EXISTS idx_quality_columns_run_ord ON quality_columns(run_id, ordinal)",
    ),
    (
        "field_changes",
        "CREATE INDEX IF NOT EXISTS idx_field_changes_run_ord ON field_changes(run_id, ordinal)",
    ),
    (
        "lineage_exports",
        "CREATE INDEX IF NOT EXISTS idx_lineage_exports_run ON lineage_exports(run_id)",
    ),
)


def _ensure_duckdb_indexes(db):
    for table, statement in _DUCKDB_INDEX_STATEMENTS:
        if duckdb_table_exists(db, table):
            db.execute(statement)


DUCKDB_MIGRATIONS = (("0001_duckdb_indexes", _ensure_duckdb_indexes),)

_NUMERIC_SQL_TYPES = frozenset(
    {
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
    }
)


def _is_numeric_sql_type(sql_type):
    upper = str(sql_type).upper()
    return upper.startswith("DECIMAL(") or upper in _NUMERIC_SQL_TYPES


def _json(value):
    return json.dumps(value, default=str, ensure_ascii=False, allow_nan=False)


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def _table(run_id):
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise ProjectError("Invalid run identifier.")
    return "clean_" + run_id


def _type(values):
    present = [v for v in values if v is not None]
    if present and all(isinstance(v, date) and not isinstance(v, datetime) for v in present):
        return "DATE"
    if present and all(isinstance(v, (int, Decimal)) and not isinstance(v, bool) for v in present):
        nums = [v if isinstance(v, Decimal) else Decimal(v) for v in present]
        if all(v.is_finite() for v in nums):
            scale = max(0, max(-v.as_tuple().exponent for v in nums))
            whole = max(1, max(v.adjusted() + 1 for v in nums))
            if scale + whole <= 38:
                return f"DECIMAL({max(1, scale + whole)},{scale})"
    return "VARCHAR"


def _insert_rows(db, table, rows, width, checkpoint):
    """Bind one list per column and let the target schema convert each value."""
    source = iter(rows)
    batch_size = max(1, min(4096, 65536 // width))
    query = f"INSERT INTO {table} SELECT " + ",".join(["unnest(?::VARCHAR[])"] * width)
    while batch := list(islice(source, batch_size)):
        checkpoint()
        columns = [
            [None if value is None else str(value) for value in column]
            for column in zip(*batch, strict=True)
        ]
        db.execute(query, columns)


@dataclass(frozen=True)
class Run:
    run_id: str
    name: str
    version_no: int
    status: str
    started_at: str
    ended_at: str | None
    source: str
    input_count: int | None
    accepted: int | None
    excluded: int | None
    flagged: int | None
    error: str | None
    columns: tuple[str, ...]
    types: tuple[str, ...]


class AnalyticsStore:
    def __init__(self, project):
        self.project = project
        self.path = project.workspace / "analytics.duckdb"

    def _cleanup_new_db(self):
        self.path.unlink(missing_ok=True)
        self.path.with_name(self.path.name + ".wal").unlink(missing_ok=True)
        self.path.with_name(self.path.name + ".tmp").unlink(missing_ok=True)

    @contextmanager
    def connect(self, *, write=False):
        with _connect(self.project.database_path, mode="ro") as db:
            SourceStore(self.project)._verify(db, write=write)
        exists = self.path.exists()
        if not write and not exists:
            raise ProjectError("No analytical runs exist in this project.")
        try:
            db = duckdb.connect(str(self.path), read_only=not write)
        except duckdb.Error as exc:
            if write and not exists:
                self._cleanup_new_db()
            raise ProjectError(f"Could not open analytics database: {exc}") from exc
        initialized = False
        try:
            try:
                if write and not exists:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS dataflow_identity (project_id VARCHAR PRIMARY KEY)"
                    )
                    db.execute(
                        "INSERT INTO dataflow_identity SELECT ? WHERE NOT EXISTS (SELECT 1 FROM dataflow_identity)",
                        [self.project.project_id],
                    )
                if not duckdb_table_exists(db, "dataflow_identity"):
                    raise ProjectError("Existing analytics file is not a DataFlow database.")
                identity = db.execute("SELECT project_id FROM dataflow_identity").fetchall()
                if identity != [(self.project.project_id,)]:
                    raise ProjectError("Analytics database belongs to a different project.")
                if write:
                    db.execute("""CREATE TABLE IF NOT EXISTS runs (run_id VARCHAR PRIMARY KEY, name VARCHAR,
                        version_no INTEGER, status VARCHAR, started_at VARCHAR, ended_at VARCHAR,
                        source VARCHAR, input_count BIGINT, accepted BIGINT, excluded BIGINT, flagged BIGINT,
                        error VARCHAR, columns_json VARCHAR, types_json VARCHAR, version_json VARCHAR, source_json VARCHAR)""")
                    db.execute("""CREATE TABLE IF NOT EXISTS run_logs (run_id VARCHAR, ordinal INTEGER, step_id VARCHAR,
                        operation VARCHAR, status VARCHAR, rows_in BIGINT, rows_out BIGINT, excluded BIGINT,
                        flagged BIGINT, filtered BIGINT, elapsed_ms DOUBLE, notes VARCHAR)""")
                    db.execute("""CREATE TABLE IF NOT EXISTS review_events (run_id VARCHAR, ordinal BIGINT,
                        source_row BIGINT, step_id VARCHAR, code VARCHAR, reason VARCHAR, excluded BOOLEAN,
                        column_name VARCHAR, related_row BIGINT, original_json VARCHAR, working_json VARCHAR)""")
                    db.execute("""CREATE TABLE IF NOT EXISTS row_outcomes (run_id VARCHAR, source_row BIGINT,
                        status VARCHAR, flagged BOOLEAN, excluded_step VARCHAR)""")
                    db.execute("""CREATE TABLE IF NOT EXISTS quality_columns (run_id VARCHAR, ordinal INTEGER,
                        column_name VARCHAR, storage_type VARCHAR, missing BIGINT, distinct_values BIGINT)""")
                    db.execute("CREATE TABLE IF NOT EXISTS quality_scores (run_id VARCHAR PRIMARY KEY, comparison_json VARCHAR)")
                    db.execute("CREATE TABLE IF NOT EXISTS lineage_runs (run_id VARCHAR PRIMARY KEY)")
                    db.execute("""CREATE TABLE IF NOT EXISTS field_changes (run_id VARCHAR, ordinal BIGINT,
                        source_row BIGINT, step_id VARCHAR, kind VARCHAR, column_name VARCHAR,
                        inputs_json VARCHAR, before_json VARCHAR, after_json VARCHAR)""")
                    db.execute("CREATE TABLE IF NOT EXISTS lineage_exports (run_id VARCHAR, kind VARCHAR, path VARCHAR, created_at VARCHAR)")
                    ensure_duckdb_migrations(db, DUCKDB_MIGRATIONS)
                    _ensure_duckdb_indexes(db)
                initialized = True
            except duckdb.Error as exc:
                raise ProjectError(f"Could not read analytics database: {exc}") from exc
            yield db
        finally:
            db.close()
            if write and not exists and not initialized:
                self._cleanup_new_db()

    @contextmanager
    def _session(self, db=None):
        if db is not None:
            yield db
        else:
            with self.connect() as conn:
                yield conn

    def start(self, version, source):
        run_id = uuid4().hex
        with self.connect(write=True) as db:
            db.execute(
                """INSERT INTO runs VALUES (?,?,?,?,?,NULL,?,NULL,NULL,NULL,NULL,NULL,'[]','[]',?,?)""",
                [
                    run_id,
                    version.name,
                    version.version_no,
                    "running",
                    _now(),
                    source.title,
                    _json({**asdict(version), "steps": [s.to_dict() for s in version.steps]}),
                    _json({
                        **asdict(source),
                        "path": stored_source_path(self.project.workspace, source.path),
                    }),
                ],
            )
        return run_id

    @staticmethod
    def _logs(db, run_id, logs):
        if logs:
            db.executemany(
                "INSERT INTO run_logs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        i,
                        log.step_id,
                        log.operation,
                        log.status,
                        log.rows_in,
                        log.rows_out,
                        log.excluded,
                        log.flagged,
                        log.filtered,
                        log.elapsed_ms,
                        _json(log.notes),
                    )
                    for i, log in enumerate(logs)
                ],
            )

    def complete(self, run_id, result, *, is_cancelled=None):
        def checkpoint():
            if is_cancelled and is_cancelled():
                raise PipelineCancelled("Cancelled while publishing results.")

        table = _table(run_id)
        columns = result.clean.columns
        stats = []
        for i, column in enumerate(columns):
            checkpoint()
            values = [row.values[i] for row in result.clean.rows]
            present = {value for value in values if not missing(value)}
            stats.append((
                run_id, i, column, _type(values),
                sum(missing(value) for value in values), len(present),
            ))
        types = tuple(stat[3] for stat in stats)
        with self.connect(write=True) as db:
            db.execute("BEGIN TRANSACTION")
            try:
                self._require_running(db, run_id)
                db.execute(
                    f"CREATE TABLE {table} (source_row BIGINT, "
                    + ", ".join(f"c{i} {t}" for i, t in enumerate(types))
                    + ")"
                )
                if result.clean.rows:
                    rows = ((r.source_row, *r.values) for r in result.clean.rows)
                    _insert_rows(db, table, rows, len(types) + 1, checkpoint)
                if result.review:
                    _insert_rows(
                        db,
                        "review_events",
                        (
                            (
                                run_id,
                                i,
                                e.source_row,
                                e.step_id,
                                e.code,
                                e.reason,
                                e.excluded,
                                e.column,
                                e.related_row,
                                _json(e.original),
                                _json(dict(zip(e.working_columns, e.working_values, strict=True))),
                            )
                            for i, e in enumerate(result.review)
                        ),
                        11,
                        checkpoint,
                    )
                if result.outcomes:
                    _insert_rows(
                        db,
                        "row_outcomes",
                        (
                            (run_id, o.source_row, o.status, o.flagged, o.excluded_step)
                            for o in result.outcomes
                        ),
                        5,
                        checkpoint,
                    )
                self._logs(db, run_id, result.step_logs)
                db.executemany("INSERT INTO quality_columns VALUES (?,?,?,?,?,?)", stats)
                if result.quality_comparison is not None:
                    db.execute("INSERT INTO quality_scores VALUES (?,?)", [run_id, _json(result.quality_comparison)])
                if result.field_changes is not None:
                    db.execute("INSERT INTO lineage_runs VALUES (?)", [run_id])
                    _insert_rows(db, "field_changes", (
                        (run_id, i, c.source_row, c.step_id, c.kind, c.column, _json(c.inputs), _json(c.before), _json(c.after))
                        for i, c in enumerate(result.field_changes)
                    ), 9, checkpoint)
                db.execute(
                    """UPDATE runs SET status='completed', ended_at=?, input_count=?, accepted=?, excluded=?,
                    flagged=?, columns_json=?, types_json=? WHERE run_id=?""",
                    [
                        _now(),
                        result.input_count,
                        result.accepted_count,
                        result.excluded_count,
                        result.flagged_count,
                        _json(columns),
                        _json(types),
                        run_id,
                    ],
                )
                checkpoint()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    @staticmethod
    def _require_running(db, run_id):
        if db.execute("SELECT status FROM runs WHERE run_id=?", [run_id]).fetchone() != (
            "running",
        ):
            raise ProjectError("Run is not active.")

    def fail(self, run_id, status, error, logs=()):
        if status not in ("failed", "cancelled"):
            raise ProjectError("Invalid terminal run status.")
        with self.connect(write=True) as db:
            db.execute("BEGIN TRANSACTION")
            try:
                self._require_running(db, run_id)
                self._logs(db, run_id, logs)
                db.execute(
                    "UPDATE runs SET status=?, ended_at=?, error=? WHERE run_id=?",
                    [status, _now(), error, run_id],
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def recover_interrupted(self):
        """Mark unfinished attempts as failed, only under the exclusive execution lease."""
        if not self.path.exists():
            return 0
        with self.connect(write=True) as db:
            count = db.execute("SELECT count(*) FROM runs WHERE status='running'").fetchone()[0]
            db.execute(
                "UPDATE runs SET status='failed', ended_at=?, error=? WHERE status='running'",
                [
                    _now(),
                    "Interrupted: the previous execution ended before publishing results. Start a new run to retry.",
                ],
            )
        return count

    def list_runs(self, *, status=None, limit=None, db=None):
        if db is None and not self.path.exists():
            return []
        query = """SELECT run_id,name,version_no,status,started_at,ended_at,source,input_count,
            accepted,excluded,flagged,error,columns_json,types_json FROM runs"""
        params = []
        if status is not None:
            query += " WHERE status=?"
            params.append(status)
        query += " ORDER BY started_at DESC,rowid DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._session(db) as conn:
            rows = conn.execute(query, params).fetchall()
        return [Run(*r[:12], tuple(json.loads(r[12])), tuple(json.loads(r[13]))) for r in rows]

    def get(self, run_id, db=None):
        query = """SELECT run_id,name,version_no,status,started_at,ended_at,source,input_count,
            accepted,excluded,flagged,error,columns_json,types_json FROM runs WHERE run_id=?"""
        with self._session(db) as conn:
            row = conn.execute(query, [run_id]).fetchone()
        if row is None:
            raise ProjectError("Run does not exist in this project.")
        return Run(*row[:12], tuple(json.loads(row[12])), tuple(json.loads(row[13])))

    def logs(self, run_id, db=None):
        with self._session(db) as conn:
            return conn.execute(
                """SELECT step_id,operation,status,rows_in,rows_out,excluded,flagged,filtered,elapsed_ms,notes
                FROM run_logs WHERE run_id=? ORDER BY ordinal""",
                [run_id],
            ).fetchall()

    def quality(self, run_id, db=None):
        with self._session(db) as conn:
            if not duckdb_table_exists(conn, "quality_columns"):
                return []
            return conn.execute(
                "SELECT column_name,storage_type,missing,distinct_values FROM quality_columns WHERE run_id=? ORDER BY ordinal",
                [run_id],
            ).fetchall()

    def quality_scores(self, run_id, db=None):
        with self._session(db) as conn:
            if not duckdb_table_exists(conn, "quality_scores"):
                return None
            row = conn.execute("SELECT comparison_json FROM quality_scores WHERE run_id=?", [run_id]).fetchone()
            return json.loads(row[0]) if row else None

    def review_codes(self, run_id, db=None):
        with self._session(db) as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT code FROM review_events WHERE run_id=? ORDER BY code", [run_id]
                ).fetchall()
            ]

    def review(self, run_id, limit=None, *, code=None, db=None):
        with self._session(db) as conn:
            sql = """SELECT source_row,step_id,code,reason,excluded,column_name,related_row,original_json,working_json
                FROM review_events WHERE run_id=?"""
            params = [run_id]
            if code is not None:
                sql += " AND code=?"
                params.append(code)
            sql += " ORDER BY ordinal"
            if limit is not None:
                sql += " LIMIT ?"
                params.append(limit)
            return conn.execute(sql, params).fetchall()

    @contextmanager
    def stream_clean(self, run_id, batch_size=4096):
        size = max(1, int(batch_size))
        with self.connect() as db:
            run = self.get(run_id, db=db)
            cursor = db.execute(self.clean_query(run))

            def batches():
                while batch := cursor.fetchmany(size):
                    yield batch

            yield run.columns, batches()

    @contextmanager
    def stream_review(self, run_id, batch_size=4096, *, code=None):
        size = max(1, int(batch_size))
        with self.connect() as db:
            sql = """SELECT source_row,step_id,code,reason,excluded,column_name,related_row,original_json,working_json
                FROM review_events WHERE run_id=?"""
            params = [run_id]
            if code is not None:
                sql += " AND code=?"
                params.append(code)
            sql += " ORDER BY ordinal"
            cursor = db.execute(sql, params)

            def batches():
                while batch := cursor.fetchmany(size):
                    yield batch

            yield REVIEW_HEADERS, batches()

    def iter_clean(self, run_id, batch_size=4096):
        with self.stream_clean(run_id, batch_size=batch_size) as (_, batches):
            for batch in batches:
                yield from batch

    def iter_review(self, run_id, batch_size=4096, *, code=None):
        with self.stream_review(run_id, batch_size=batch_size, code=code) as (_, batches):
            for batch in batches:
                yield from batch

    def clean_query(self, run):
        if run.status != "completed":
            raise ProjectError("Only completed runs have clean results.")
        # Internal column names prevent collisions with SQL keywords or source headers.
        return f"SELECT {', '.join(f'c{i}' for i in range(len(run.columns)))} FROM {_table(run.run_id)} ORDER BY source_row"

    def clean(self, run_id, limit=None):
        run = self.get(run_id)
        with self.connect() as db:
            return db.execute(
                self.clean_query(run) + (" LIMIT ?" if limit is not None else ""),
                [limit] if limit is not None else [],
            ).fetchall()

    def distinct_values(self, run, column):
        index = run.columns.index(column)
        with self.connect() as db:
            rows = db.execute(
                f"SELECT DISTINCT c{index} FROM {_table(run.run_id)} "
                f"ORDER BY CAST(c{index} AS VARCHAR) NULLS FIRST"
            ).fetchall()
        return [row[0] for row in rows]

    def summarize(self, run, *, group, measure, operation, filter_column, filter_value):
        from dataflow.engine.analysis import summarize

        if operation not in ("count", "sum", "average", "min", "max"):
            raise ProjectError("Unsupported aggregation.")
        if any(c is not None and c not in run.columns for c in (group, measure, filter_column)):
            raise ProjectError("Choose columns from the completed run.")
        if operation != "count" and measure is None:
            raise ProjectError("Select a numeric measure.")

        table = _table(run.run_id)
        clause, params = "", []
        if filter_column is not None:
            fi = run.columns.index(filter_column)
            if filter_value is None:
                clause = f" WHERE c{fi} IS NULL"
            else:
                clause = f" WHERE CAST(c{fi} AS VARCHAR) IS NOT DISTINCT FROM ?"
                params = [str(filter_value)]
        group_sql = f"c{run.columns.index(group)}" if group is not None else None
        with self.connect() as db:
            if operation == "count":
                if group_sql is None:
                    count = db.execute(f"SELECT count(*) FROM {table}{clause}", params).fetchone()[0]
                    return count, 0, count, [("All rows", count)] if count else []
                groups = db.execute(
                    f"SELECT {group_sql},count(*) AS n FROM {table}{clause} "
                    f"GROUP BY {group_sql} ORDER BY n DESC,min(source_row)", params
                ).fetchall()
                count = sum(value for _, value in groups)
                return count, 0, count, groups

            m_idx = run.columns.index(measure)
            m_type = run.types[m_idx] if m_idx < len(run.types) else "VARCHAR"
            if _is_numeric_sql_type(m_type):
                m_col = f"c{m_idx}"
                agg_fn = "SUM" if operation in ("sum", "average") else operation.upper()
                try:
                    if group_sql is None:
                        matched, non_null, agg_val = db.execute(
                            f"SELECT COUNT(*), COUNT({m_col}), {agg_fn}({m_col}) FROM {table}{clause}",
                            params,
                        ).fetchone()
                        if matched == 0:
                            return 0, 0, None, []
                        skipped = matched - non_null
                        if non_null == 0:
                            total = None
                        elif operation == "average":
                            with localcontext() as ctx:
                                ctx.prec = 38
                                total = Decimal(agg_val) / non_null
                        else:
                            total = Decimal(agg_val)
                        return matched, skipped, total, [("All rows", total)]

                    rows = db.execute(
                        f"SELECT {group_sql}, COUNT(*), COUNT({m_col}), {agg_fn}({m_col}) "
                        f"FROM {table}{clause} GROUP BY {group_sql}",
                        params,
                    ).fetchall()
                    matched = sum(r[1] for r in rows)
                    non_null_total = sum(r[2] for r in rows)
                    skipped = matched - non_null_total
                    if operation == "average":
                        with localcontext() as ctx:
                            ctx.prec = 700
                            overall_sum = sum(
                                (Decimal(r[3]) for r in rows if r[3] is not None), Decimal(0)
                            )
                        with localcontext() as ctx:
                            ctx.prec = 38
                            total = (overall_sum / non_null_total) if non_null_total else None
                            result = [
                                (r[0], (Decimal(r[3]) / r[2]) if r[2] else None) for r in rows
                            ]
                    else:
                        result = [
                            (r[0], Decimal(r[3]) if r[3] is not None else None) for r in rows
                        ]
                        non_null_vals = [v for _, v in result if v is not None]
                        if not non_null_vals:
                            total = None
                        elif operation == "sum":
                            with localcontext() as ctx:
                                ctx.prec = 700
                                total = sum(non_null_vals, Decimal(0))
                        elif operation == "min":
                            total = min(non_null_vals)
                        else:
                            total = max(non_null_vals)
                    result.sort(
                        key=lambda item: (item[1] is not None, item[1] if item[1] is not None else 0),
                        reverse=True,
                    )
                    return matched, skipped, total, result
                except duckdb.Error:
                    pass

            columns = tuple(dict.fromkeys(c for c in (group, measure) if c is not None))
            select = ",".join(f"c{run.columns.index(c)}" for c in columns)
            cursor = db.execute(f"SELECT {select} FROM {table}{clause} ORDER BY source_row", params)

            def rows():
                while batch := cursor.fetchmany(4096):
                    yield from batch

            return summarize(columns, rows(), group=group, measure=measure, operation=operation)

    def review_rows(self, run, *, status=None, limit=100, offset=0):
        """Page through a completed snapshot with one outcome per input row."""
        if run.status != "completed":
            raise ProjectError("Only completed runs have row outcomes.")
        clean_columns = "".join(f", c.c{i}" for i in range(len(run.columns)))
        with self.connect() as db:
            source = db.execute("SELECT source_json FROM runs WHERE run_id=?", [run.run_id]).fetchone()
            if source is None:
                raise ProjectError("Run does not exist in this project.")
            source_columns = tuple(json.loads(source[0])["columns"])
            query = f"""SELECT o.source_row, o.status, o.flagged, e.reason, e.original_json
                {clean_columns}
                FROM row_outcomes o
                LEFT JOIN review_events e ON e.run_id=o.run_id AND e.source_row=o.source_row AND e.excluded
                LEFT JOIN {_table(run.run_id)} c ON c.source_row=o.source_row
                WHERE o.run_id=?"""
            params = [run.run_id]
            if status is not None:
                query += " AND o.status=?"
                params.append(status)
            rows = db.execute(
                query + " ORDER BY o.source_row LIMIT ? OFFSET ?", [*params, limit, offset]
            ).fetchall()
        columns = {
            "accepted": run.columns,
            "excluded": source_columns,
        }.get(status, tuple(dict.fromkeys((*source_columns, *run.columns))))
        records = []
        for number, outcome, flagged, reason, original, *clean in rows:
            values = json.loads(original) if original else dict(zip(run.columns, clean, strict=True))
            records.append((number, outcome, flagged, reason, tuple(values.get(c) for c in columns)))
        return columns, records
