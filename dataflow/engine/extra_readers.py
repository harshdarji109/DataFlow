"""Flat JSON, Parquet and standalone SQLite table readers; raw scalar text only."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from dataflow.engine.readers import ReaderError

_MAX_JSON_BYTES = 100 * 1024 * 1024


def _checked_source_path(path, label):
    target = Path(path)
    if target.is_symlink():
        raise ReaderError(f"Symbolic links are not supported for {label} sources.")
    return target.resolve()


def scalar(value):
    if value is None:
        return ""
    if isinstance(value, (str, bool, int, float, Decimal, date, time)):
        return str(value)
    raise ReaderError("Nested values and binary cells are not supported in flat sources.")


def columns_checked(names):
    names = tuple(names)
    if (
        not names
        or any(not isinstance(n, str) or not n.strip() or n != n.strip() for n in names)
        or len(set(names)) != len(names)
    ):
        raise ReaderError("Source columns must be nonempty and unique.")
    return names


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReaderError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ReaderError(f"Invalid JSON number: {value}")


@contextmanager
def open_json(path, options):
    resolved = _checked_source_path(path, "JSON")
    try:
        if resolved.stat().st_size > _MAX_JSON_BYTES:
            raise ReaderError("JSON source exceeds the 100 MiB size limit.")
        with resolved.open(encoding="utf-8-sig") as stream:
            data = json.load(
                stream,
                object_pairs_hook=_pairs,
                parse_float=Decimal,
                parse_constant=_invalid_constant,
            )
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ReaderError(f"Could not read JSON: {exc}") from exc
    if not isinstance(data, list) or not data or not all(isinstance(row, dict) for row in data):
        raise ReaderError("JSON must be a nonempty array of flat objects.")
    columns = columns_checked(dict.fromkeys(key for row in data for key in row))
    # Validate all cells so the preview cannot hide unsupported nested records.
    rows = [tuple(scalar(row.get(c)) for c in columns) for row in data]
    yield columns, iter(rows)


@contextmanager
def open_parquet(path, options):
    import duckdb

    resolved = _checked_source_path(path, "Parquet")
    try:
        with duckdb.connect(
            ":memory:",
            config={
                "allow_unsigned_extensions": "false",
                "autoinstall_known_extensions": "false",
                "autoload_known_extensions": "false",
                "memory_limit": "256MB",
                "threads": "2",
            },
        ) as db:
            db.execute("SET lock_configuration=true")
            cursor = db.execute(
                "SELECT * FROM read_parquet(?, hive_partitioning=false)", [str(resolved)]
            )
            columns = columns_checked(d[0] for d in cursor.description)

            def rows():
                while batch := cursor.fetchmany(1024):
                    yield from (tuple(scalar(v) for v in row) for row in batch)

            yield columns, rows()
    except duckdb.Error as exc:
        raise ReaderError(f"Could not read Parquet: {exc}") from exc


def verify_sqlite_snapshot(path):
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ReaderError(
                "SQLite has pending journal/WAL data. Close the writer and use a checkpointed standalone database copy."
            )


@contextmanager
def _sqlite(path):
    resolved = _checked_source_path(path, "SQLite")
    verify_sqlite_snapshot(resolved)
    if not resolved.is_file():
        raise ReaderError("SQLite file does not exist.")
    try:
        db = sqlite3.connect(resolved.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            yield db
        finally:
            db.close()
            verify_sqlite_snapshot(resolved)
    except sqlite3.Error as exc:
        raise ReaderError(f"Could not read SQLite: {exc}") from exc


def _tables(db):
    return tuple(
        row[1]
        for row in db.execute("PRAGMA table_list")
        if row[0] == "main" and row[2] == "table" and not row[1].startswith("sqlite_")
    )


def list_tables(path):
    with _sqlite(path) as db:
        return tuple(sorted(_tables(db)))


@contextmanager
def open_sqlite(path, options):
    with _sqlite(path) as db:
        name = options.table
        if not name or name not in _tables(db):
            raise ReaderError(
                "Choose an existing SQLite table (views and virtual tables are not supported)."
            )
        quoted = '"' + name.replace('"', '""') + '"'
        cursor = db.execute(f"SELECT * FROM {quoted}")
        columns = columns_checked(d[0] for d in cursor.description)
        yield columns, (tuple(scalar(v) for v in row) for row in cursor)
