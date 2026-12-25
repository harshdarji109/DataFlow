"""Saved analytics definitions and a shared filtered aggregation/drill-down contract."""

import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import localcontext
from uuid import uuid4

from dataflow.engine.analysis import parse_numeric, summarize
from dataflow.engine.dataset import load_dataset
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.lineage import _exists
from dataflow.storage.metadata import ProjectError, _connect, _now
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


def calculate(project, config):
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
    with data_rows(project, config) as (columns, rows):
        index = columns.index(column)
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
            if not _exists(db, "dashboard_definitions"):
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
            db.execute(
                "INSERT INTO dashboard_definitions VALUES (?,?,?,?) ON CONFLICT(dashboard_id) DO UPDATE SET name=excluded.name,definition_json=excluded.definition_json,updated_at=excluded.updated_at",
                (saved.dashboard_id, saved.name, json.dumps(asdict(saved)), _now()),
            )
        return saved

    def delete(self, dashboard_id):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if _exists(db, "dashboard_definitions"):
                db.execute(
                    "DELETE FROM dashboard_definitions WHERE dashboard_id=?", (dashboard_id,)
                )
