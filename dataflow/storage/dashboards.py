"""Saved analytics definitions and a shared filtered aggregation/drill-down contract."""

import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from uuid import uuid4

import duckdb

from dataflow.engine.analysis import parse_numeric, summarize
from dataflow.engine.dataset import load_dataset
from dataflow.storage.analytics import _NUMERIC_SQL_TYPES, AnalyticsStore, _table
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, _now, ensure_project_migrations
from dataflow.storage.sources import SourceStore


@dataclass(frozen=True)
class Dashboard:
    name: str
    target_id: str
    target_type: str = "run"
    group: str | None = None
    measure: str | None = None
    operation: str = "count"
    chart: str = "bar"
    filters: tuple = ()
    date_column: str | None = None
    date_from: str = ""
    date_to: str = ""
    dashboard_id: str = ""


@dataclass(frozen=True)
class DashboardResult:
    matched: int
    skipped: int
    aggregate: object
    groups: tuple
    bins: tuple = ()


def targets(project):
    return [
        ("run", r.run_id, f"{r.name} v{r.version_no} - {r.run_id[:8]}", r.columns)
        for r in AnalyticsStore(project).list_runs(status="completed")
    ] + [
        ("source", s.source_id, f"Source - {s.title}", s.columns)
        for s in SourceStore(project).list_sources()
    ]


def target(project, config):
    item = next(
        (t for t in targets(project) if t[:2] == (config.target_type, config.target_id)), None
    )
    if not item:
        raise ProjectError("Dashboard data source is unavailable.")
    return item


def validate(project, config):
    columns = target(project, config)[3]
    if config.operation not in ("count", "sum", "average", "min", "max"):
        raise ProjectError("Choose a supported aggregation.")
    if config.chart not in ("bar", "column", "line", "distribution"):
        raise ProjectError("Choose a supported chart.")
    if any(
        c is not None and c not in columns
        for c in (config.group, config.measure, config.date_column)
    ):
        raise ProjectError("Dashboard columns are unavailable in this dataset.")
    if (config.operation != "count" or config.chart == "distribution") and not config.measure:
        raise ProjectError("Select a numeric measure.")
    for column, value in config.filters:
        if column not in columns or (value is not None and not isinstance(value, str)):
            raise ProjectError("Filter columns or values are invalid.")
    start = date.fromisoformat(config.date_from) if config.date_from else None
    end = date.fromisoformat(config.date_to) if config.date_to else None
    if (start or end) and not config.date_column:
        raise ProjectError("Choose a date column.")
    if start and end and start > end:
        raise ProjectError("Start date must precede the end date.")
    return columns


def _numeric_scale(sql_type):
    upper = str(sql_type).upper()
    match = re.fullmatch(r"DECIMAL\(\d+,(\d+)\)", upper)
    if match:
        return int(match.group(1))
    if upper in _NUMERIC_SQL_TYPES:
        return 0
    return None


def _run_where(run, config):
    conditions, params = [], []
    for column, expected in config.filters:
        idx = run.columns.index(column)
        if expected is None:
            conditions.append(f"c{idx} IS NULL")
        else:
            conditions.append(f"CAST(c{idx} AS VARCHAR) = ?")
            params.append(expected)
    if config.date_column and (config.date_from or config.date_to):
        di = run.columns.index(config.date_column)
        d_type = run.types[di] if di < len(run.types) else "VARCHAR"
        date_expr = f"c{di}" if d_type == "DATE" else f"TRY_CAST(CAST(c{di} AS VARCHAR) AS DATE)"
        if config.date_from and config.date_to:
            conditions.append(f"{date_expr} BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)")
            params.extend([config.date_from, config.date_to])
        elif config.date_from:
            conditions.append(f"{date_expr} >= CAST(? AS DATE)")
            params.append(config.date_from)
        elif config.date_to:
            conditions.append(f"{date_expr} <= CAST(? AS DATE)")
            params.append(config.date_to)
    where_sql = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    return where_sql, params


@contextmanager
def data_rows(project, config):
    columns = validate(project, config)
    if config.target_type == "source":
        source = next(
            s for s in SourceStore(project).list_sources() if s.source_id == config.target_id
        )
        dataset = load_dataset(
            source.path,
            source.options,
            expected_fingerprint=source.fingerprint,
            expected_columns=source.columns,
        )
        yield columns, (r.values for r in dataset.rows)
    else:
        store = AnalyticsStore(project)
        run = store.get(config.target_id)
        with store.connect() as db:
            cursor = db.execute(store.clean_query(run))

            def rows():
                while batch := cursor.fetchmany(4096):
                    yield from batch

            yield columns, rows()


def filter_rows(columns, rows, config):
    indices = [(columns.index(c), v) for c, v in config.filters]
    di = columns.index(config.date_column) if config.date_column else None
    start = date.fromisoformat(config.date_from) if config.date_from else None
    end = date.fromisoformat(config.date_to) if config.date_to else None
    for row in rows:
        if any((None if row[i] is None else str(row[i])) != expected for i, expected in indices):
            continue
        if di is not None and (start or end):
            try:
                value = row[di]
                day = (
                    value.date()
                    if isinstance(value, datetime)
                    else value
                    if isinstance(value, date)
                    else datetime.fromisoformat(str(value)).date()
                )
            except (TypeError, ValueError):
                continue
            if (start and day < start) or (end and day > end):
                continue
        yield row


def distribution(columns, rows, config):
    index = columns.index(config.measure)
    values = []
    matched = 0
    for row in rows:
        matched += 1
        value = parse_numeric(row[index])
        if value is not None:
            values.append(value)
    if not values:
        return matched, 0, (), ()
    low, high = min(values), max(values)
    if low == high:
        return matched, len(values), ((str(low), len(values)),), ((low, high, True),)
    with localcontext() as ctx:
        ctx.prec = 700
        edges = [low + (high - low) * i / 10 for i in range(11)]
        bins = tuple((edges[i], edges[i + 1], i == 9) for i in range(10))
        counts = [0] * 10
        for value in values:
            i = min(9, int((value - low) * 10 / (high - low)))
            counts[i] += 1
        return (
            matched,
            len(values),
            tuple(
                (f"{a.normalize()} to {b.normalize()}", count)
                for (a, b, _), count in zip(bins, counts, strict=True)
            ),
            bins,
        )


def _calculate_run(project, config, columns):
    store = AnalyticsStore(project)
    run = store.get(config.target_id)
    if run.status != "completed":
        raise ProjectError("Only completed runs have clean results.")
    table = _table(run.run_id)
    where_sql, params = _run_where(run, config)
    with store.connect() as db:
        if config.chart == "distribution":
            m_idx = columns.index(config.measure)
            m_type = run.types[m_idx] if m_idx < len(run.types) else "VARCHAR"
            scale = _numeric_scale(m_type)
            if scale is not None:
                m_col = f"c{m_idx}"
                matched, numeric, low_raw, high_raw = db.execute(
                    f"SELECT COUNT(*), COUNT({m_col}), MIN({m_col}), MAX({m_col}) FROM {table}{where_sql}",
                    params,
                ).fetchone()
                if numeric == 0:
                    return DashboardResult(matched, matched, 0, (), ())
                low, high = Decimal(low_raw), Decimal(high_raw)
                if low == high:
                    return DashboardResult(
                        matched,
                        matched - numeric,
                        numeric,
                        ((str(low), numeric),),
                        ((low, high, True),),
                    )
                with localcontext() as ctx:
                    ctx.prec = 700
                    edges = [low + (high - low) * i / 10 for i in range(11)]
                    bins = tuple((edges[i], edges[i + 1], i == 9) for i in range(10))
                    unit = Decimal(10) ** -scale
                    bounds = [edge.quantize(unit, rounding=ROUND_CEILING) for edge in edges[1:10]]
                bin_exprs = [f"COUNT(*) FILTER (WHERE {m_col} < CAST(? AS {m_type}))"]
                bin_params = [str(bounds[0])]
                for i in range(1, 9):
                    bin_exprs.append(
                        f"COUNT(*) FILTER (WHERE {m_col} >= CAST(? AS {m_type}) AND {m_col} < CAST(? AS {m_type}))"
                    )
                    bin_params.extend([str(bounds[i - 1]), str(bounds[i])])
                bin_exprs.append(f"COUNT(*) FILTER (WHERE {m_col} >= CAST(? AS {m_type}))")
                bin_params.append(str(bounds[8]))
                not_null_where = (
                    f"{where_sql} AND {m_col} IS NOT NULL"
                    if where_sql
                    else f" WHERE {m_col} IS NOT NULL"
                )
                counts = db.execute(
                    f"SELECT {', '.join(bin_exprs)} FROM {table}{not_null_where}",
                    [*bin_params, *params],
                ).fetchone()
                groups = tuple(
                    (f"{a.normalize()} to {b.normalize()}", count)
                    for (a, b, _), count in zip(bins, counts, strict=True)
                )
                return DashboardResult(matched, matched - numeric, numeric, groups, bins)

            cursor = db.execute(
                f"SELECT c{m_idx} FROM {table}{where_sql} ORDER BY source_row", params
            )

            def measure_rows():
                while batch := cursor.fetchmany(4096):
                    yield from batch

            matched, numeric, groups, bins = distribution(
                (config.measure,), measure_rows(), config
            )
            return DashboardResult(matched, matched - numeric, numeric, groups, bins)

        if config.operation == "count":
            if config.group is None:
                count = db.execute(f"SELECT COUNT(*) FROM {table}{where_sql}", params).fetchone()[0]
                return DashboardResult(count, 0, count, (("All rows", count),) if count else ())
            g_idx = columns.index(config.group)
            rows = db.execute(
                f"SELECT c{g_idx}, COUNT(*) AS n FROM {table}{where_sql} GROUP BY c{g_idx}",
                params,
            ).fetchall()
            count = sum(v for _, v in rows)
            if config.chart == "line":
                rows.sort(key=lambda item: (item[0] is None, str(item[0])))
            else:
                rows.sort(
                    key=lambda item: (item[1] is not None, item[1] if item[1] is not None else 0),
                    reverse=True,
                )
            return DashboardResult(count, 0, count, tuple(rows))

        m_idx = columns.index(config.measure)
        m_type = run.types[m_idx] if m_idx < len(run.types) else "VARCHAR"
        scale = _numeric_scale(m_type)
        if scale is not None:
            m_col = f"c{m_idx}"
            agg_fn = "SUM" if config.operation in ("sum", "average") else config.operation.upper()
            try:
                if config.group is None:
                    matched, non_null, agg_val = db.execute(
                        f"SELECT COUNT(*), COUNT({m_col}), {agg_fn}({m_col}) FROM {table}{where_sql}",
                        params,
                    ).fetchone()
                    if matched == 0:
                        return DashboardResult(0, 0, None, ())
                    skipped = matched - non_null
                    if non_null == 0:
                        total = None
                    elif config.operation == "average":
                        with localcontext() as ctx:
                            ctx.prec = 38
                            total = Decimal(agg_val) / non_null
                    else:
                        total = Decimal(agg_val)
                    return DashboardResult(matched, skipped, total, (("All rows", total),))

                g_idx = columns.index(config.group)
                rows = db.execute(
                    f"SELECT c{g_idx}, COUNT(*), COUNT({m_col}), {agg_fn}({m_col}) "
                    f"FROM {table}{where_sql} GROUP BY c{g_idx}",
                    params,
                ).fetchall()
                matched = sum(r[1] for r in rows)
                non_null_total = sum(r[2] for r in rows)
                skipped = matched - non_null_total
                if config.operation == "average":
                    with localcontext() as ctx:
                        ctx.prec = 700
                        overall_sum = sum(
                            (Decimal(r[3]) for r in rows if r[3] is not None), Decimal(0)
                        )
                    with localcontext() as ctx:
                        ctx.prec = 38
                        total = (overall_sum / non_null_total) if non_null_total else None
                        groups = [(r[0], (Decimal(r[3]) / r[2]) if r[2] else None) for r in rows]
                else:
                    groups = [
                        (r[0], Decimal(r[3]) if r[3] is not None else None) for r in rows
                    ]
                    non_null_vals = [v for _, v in groups if v is not None]
                    if not non_null_vals:
                        total = None
                    elif config.operation == "sum":
                        with localcontext() as ctx:
                            ctx.prec = 700
                            total = sum(non_null_vals, Decimal(0))
                    elif config.operation == "min":
                        total = min(non_null_vals)
                    else:
                        total = max(non_null_vals)
                if config.chart == "line":
                    groups.sort(key=lambda item: (item[0] is None, str(item[0])))
                else:
                    groups.sort(
                        key=lambda item: (
                            item[1] is not None,
                            item[1] if item[1] is not None else 0,
                        ),
                        reverse=True,
                    )
                return DashboardResult(matched, skipped, total, tuple(groups))
            except duckdb.Error:
                pass

        sel_cols = tuple(dict.fromkeys(c for c in (config.group, config.measure) if c is not None))
        select = ",".join(f"c{columns.index(c)}" for c in sel_cols)
        cursor = db.execute(f"SELECT {select} FROM {table}{where_sql} ORDER BY source_row", params)

        def stream_rows():
            while batch := cursor.fetchmany(4096):
                yield from batch

        count, skipped, total, groups = summarize(
            sel_cols,
            stream_rows(),
            group=config.group,
            measure=config.measure,
            operation=config.operation,
        )
        if config.chart == "line":
            groups.sort(key=lambda item: (item[0] is None, str(item[0])))
        return DashboardResult(count, skipped, total, tuple(groups))


def calculate(project, config):
    columns = validate(project, config)
    if config.target_type == "run":
        return _calculate_run(project, config, columns)
    with data_rows(project, config) as (columns, rows):
        filtered = filter_rows(columns, rows, config)
        if config.chart == "distribution":
            # Distribution charts use numeric counts, with the same filter rules as other charts.
            matched, numeric, groups, bins = distribution(columns, filtered, config)
            return DashboardResult(matched, matched - numeric, numeric, groups, bins)
        count, skipped, total, groups = summarize(
            columns,
            filtered,
            group=config.group,
            measure=config.measure,
            operation=config.operation,
        )
        if config.chart == "line":
            groups.sort(key=lambda item: (item[0] is None, str(item[0])))
        return DashboardResult(count, skipped, total, tuple(groups))


def drilldown(project, config, *, group_index=None, result=None, offset=0, limit=100):
    if not 0 <= offset or not 1 <= limit <= 1000:
        raise ProjectError("Invalid page size.")
    if group_index is not None and (result is None or not 0 <= group_index < len(result.groups)):
        raise ProjectError("Choose a displayed group.")
    columns = validate(project, config)
    if config.target_type == "run":
        store = AnalyticsStore(project)
        run = store.get(config.target_id)
        if run.status != "completed":
            raise ProjectError("Only completed runs have clean results.")
        table = _table(run.run_id)
        where_sql, params = _run_where(run, config)
        extra_cond, extra_params, use_sql = None, [], True
        if group_index is not None:
            if config.chart == "distribution":
                low, high, inclusive = result.bins[group_index]
                m_idx = columns.index(config.measure)
                m_type = run.types[m_idx] if m_idx < len(run.types) else "VARCHAR"
                scale = _numeric_scale(m_type)
                if scale is not None:
                    m_col = f"c{m_idx}"
                    with localcontext() as ctx:
                        ctx.prec = 700
                        unit = Decimal(10) ** -scale
                        low_bound = low.quantize(unit, rounding=ROUND_CEILING)
                        high_bound = (
                            high if inclusive else high.quantize(unit, rounding=ROUND_CEILING)
                        )
                    op_high = "<=" if inclusive else "<"
                    extra_cond = (
                        f"{m_col} IS NOT NULL AND {m_col} >= CAST(? AS {m_type}) "
                        f"AND {m_col} {op_high} CAST(? AS {m_type})"
                    )
                    extra_params = [str(low_bound), str(high_bound)]
                else:
                    use_sql = False
            elif config.group is not None:
                g_idx = columns.index(config.group)
                g_val = result.groups[group_index][0]
                if g_val is None:
                    extra_cond = f"c{g_idx} IS NULL"
                else:
                    extra_cond = f"c{g_idx} = ?"
                    extra_params = [g_val]

        with store.connect() as db:
            select_cols = ", ".join(f"c{i}" for i in range(len(columns)))
            if use_sql:
                if extra_cond:
                    full_where = (
                        f"{where_sql} AND {extra_cond}" if where_sql else f" WHERE {extra_cond}"
                    )
                else:
                    full_where = where_sql
                all_params = [*params, *extra_params]
                total = db.execute(
                    f"SELECT COUNT(*) FROM {table}{full_where}", all_params
                ).fetchone()[0]
                page = db.execute(
                    f"SELECT {select_cols} FROM {table}{full_where} ORDER BY source_row LIMIT ? OFFSET ?",
                    [*all_params, limit, offset],
                ).fetchall()
                return columns, page, total

            low, high, inclusive = result.bins[group_index]
            m_idx = columns.index(config.measure)
            cursor = db.execute(
                f"SELECT {select_cols} FROM {table}{where_sql} ORDER BY source_row", params
            )
            page, total = [], 0
            while batch := cursor.fetchmany(4096):
                for row in batch:
                    value = parse_numeric(row[m_idx])
                    if value is None or not (
                        low <= value <= high if inclusive else low <= value < high
                    ):
                        continue
                    if offset <= total < offset + limit:
                        page.append(row)
                    total += 1
            return columns, page, total

    with data_rows(project, config) as (columns, rows):
        selected = filter_rows(columns, rows, config)
        page, total = [], 0
        for row in selected:
            if group_index is not None:
                if config.chart == "distribution":
                    low, high, inclusive = result.bins[group_index]
                    value = parse_numeric(row[columns.index(config.measure)])
                    if value is None or not (
                        low <= value <= high if inclusive else low <= value < high
                    ):
                        continue
                elif (
                    config.group is not None
                    and row[columns.index(config.group)] != result.groups[group_index][0]
                ):
                    continue
            if offset <= total < offset + limit:
                page.append(row)
            total += 1
        return columns, page, total


def distinct(project, config, column):
    columns = validate(project, config)
    index = columns.index(column)
    if config.target_type == "run":
        store = AnalyticsStore(project)
        run = store.get(config.target_id)
        if run.status != "completed":
            raise ProjectError("Only completed runs have clean results.")
        with store.connect() as db:
            rows = db.execute(
                f"SELECT DISTINCT CAST(c{index} AS VARCHAR) FROM {_table(run.run_id)}"
            ).fetchall()
        return sorted((row[0] for row in rows), key=lambda v: (v is not None, v or ""))
    with data_rows(project, config) as (columns, rows):
        values = {None if row[index] is None else str(row[index]) for row in rows}
    return sorted(values, key=lambda v: (v is not None, v or ""))


def newer_run(project, config):
    if config.target_type != "run":
        raise ProjectError("Choose a completed-run dashboard.")
    store = AnalyticsStore(project)
    with store.connect() as db:
        records = db.execute(
            "SELECT run_id,version_json FROM runs WHERE status='completed' ORDER BY started_at DESC,rowid DESC"
        ).fetchall()
    previous = next((json.loads(v) for key, v in records if key == config.target_id), None)
    if previous is None:
        raise ProjectError("Saved run no longer exists.")
    for key, data in records:
        if json.loads(data).get("pipeline_id") == previous.get("pipeline_id"):
            refreshed = replace(config, target_id=key)
            validate(project, refreshed)
            return refreshed
    return config


class DashboardStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def list(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "dashboard_definitions"):
                return []
            return [
                Dashboard(
                    **{
                        **json.loads(r[0]),
                        "filters": tuple(tuple(f) for f in json.loads(r[0])["filters"]),
                    }
                )
                for r in db.execute(
                    "SELECT definition_json FROM dashboard_definitions ORDER BY name,dashboard_id"
                )
            ]

    def save(self, config):
        name = config.name.strip()
        if not name or len(name) > 100:
            raise ProjectError("Enter a dashboard name of 1-100 characters.")
        validate(self.project, config)
        saved = replace(config, name=name, dashboard_id=config.dashboard_id or uuid4().hex)
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("""CREATE TABLE IF NOT EXISTS dashboard_definitions (
                dashboard_id TEXT PRIMARY KEY, name TEXT NOT NULL, definition_json TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            ensure_project_migrations(db)
            db.execute(
                "INSERT INTO dashboard_definitions VALUES (?,?,?,?) ON CONFLICT(dashboard_id) DO UPDATE SET name=excluded.name,definition_json=excluded.definition_json,updated_at=excluded.updated_at",
                (saved.dashboard_id, saved.name, json.dumps(asdict(saved)), _now()),
            )
        return saved

    def delete(self, dashboard_id):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if sqlite_table_exists(db, "dashboard_definitions"):
                db.execute(
                    "DELETE FROM dashboard_definitions WHERE dashboard_id=?", (dashboard_id,)
                )
