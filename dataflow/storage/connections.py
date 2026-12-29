"""Saved database profiles, read-only inspection and transactional publication."""

import json
import re
import sqlite3
import urllib.parse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

import duckdb
import psycopg
from psycopg import sql

from dataflow.engine.dataset import load_dataset
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.shared import write_csv_rows
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import _connect, _now, ensure_project_migrations
from dataflow.storage.recovery import execution_lease
from dataflow.storage.sources import SourceStore

SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")


@dataclass(frozen=True)
class Connection:
    name: str
    kind: str
    database: str
    host: str = "localhost"
    port: int = 5432
    user: str = ""
    connection_id: str = ""
    sslmode: str = "prefer"


def redact_secret(text, password=""):
    """Redact PostgreSQL URIs, conninfo password fields, and explicit password tokens."""
    value = "" if text is None else str(text)
    value = re.sub(
        r"(?i)(postgres(?:ql)?://[^:/\s@]+:)([^@\s]+)(@)",
        r"\1[redacted]\3",
        value,
    )
    value = re.sub(r"(?i)\bpassword\s*=\s*'[^']*'", "password='[redacted]'", value)
    value = re.sub(r'(?i)\bpassword\s*=\s*"[^"]*"', 'password="[redacted]"', value)
    value = re.sub(r"(?i)\bpassword\s*=\s*([^\s'\"]+)", "password=[redacted]", value)
    if password:
        candidates = list(
            dict.fromkeys(
                s
                for s in (
                    password,
                    urllib.parse.quote(password, safe=""),
                    urllib.parse.quote_plus(password),
                )
                if s
            )
        )
        candidates.sort(key=len, reverse=True)
        for secret in candidates:
            if len(secret) >= 4:
                value = value.replace(secret, "[redacted]")
            else:
                value = re.sub(
                    rf"(?<![A-Za-z0-9]){re.escape(secret)}(?![A-Za-z0-9])",
                    "[redacted]",
                    value,
                )
    return value


def _validate_postgres(profile):
    if profile.sslmode not in SSL_MODES:
        raise ValueError(f"Choose a supported SSL mode: {', '.join(SSL_MODES)}.")
    for label, field_val in (
        ("host", profile.host),
        ("user", profile.user),
        ("database", profile.database),
    ):
        if not field_val.strip() or any(bad in field_val for bad in ("://", "=", "\n", "\r", "\x00")):
            raise ValueError(f"PostgreSQL {label} contains unsupported characters.")
    if not isinstance(profile.port, int) or isinstance(profile.port, bool) or not 1 <= profile.port <= 65535:
        raise ValueError("Enter a PostgreSQL host, port and username.")


def identifier(value):
    if not value or "\x00" in value:
        raise ValueError("Enter a valid database identifier.")
    return '"' + value.replace('"', '""') + '"'


@contextmanager
def connect(profile, password="", *, write=False):
    if profile.kind == "SQLite":
        path = Path(profile.database).expanduser().resolve()
        uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        db = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            with db:
                if not write:
                    db.execute("PRAGMA query_only=ON")
                    db.execute("BEGIN")
                else:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()
    elif profile.kind == "DuckDB":
        path = Path(profile.database).expanduser().resolve()
        if not path.is_file():
            raise ValueError("Select an existing DuckDB database.")
        with duckdb.connect(str(path), read_only=not write) as db:
            db.execute("BEGIN TRANSACTION")
            try:
                yield db
            except Exception:
                db.execute("ROLLBACK")
                raise
            else:
                db.execute("COMMIT")
    elif profile.kind == "PostgreSQL":
        _validate_postgres(profile)
        with psycopg.connect(
            host=profile.host,
            port=profile.port,
            dbname=profile.database,
            user=profile.user,
            password=password,
            sslmode=profile.sslmode,
            connect_timeout=5,
            application_name="DataFlow",
        ) as db:
            db.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if write else " READ ONLY")
            )
            db.execute("SET LOCAL statement_timeout = '60s'")
            yield db
    else:
        raise ValueError("Choose SQLite, DuckDB or PostgreSQL.")


def qualified(profile, schema, table):
    if profile.kind == "PostgreSQL":
        return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
    if profile.kind == "DuckDB":
        return identifier(schema) + "." + identifier(table)
    if schema != "main":
        raise ValueError("SQLite uses the main schema.")
    return identifier(table)


def inspect_tables(profile, password=""):
    with connect(profile, password) as db:
        if profile.kind == "DuckDB":
            return db.execute(
                "SELECT table_schema,table_name FROM information_schema.tables ORDER BY table_schema,table_name"
            ).fetchall()
        if profile.kind == "SQLite":
            return [
                ("main", r[0])
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
        return [
            tuple(r)
            for r in db.execute(
                """SELECT table_schema,table_name FROM information_schema.tables
            WHERE table_schema NOT IN ('pg_catalog','information_schema')
            ORDER BY table_schema,table_name"""
            )
        ]


def columns_for(db, profile, schema, table):
    if profile.kind == "DuckDB":
        return db.execute(
            "SELECT column_name,data_type FROM information_schema.columns WHERE table_schema=? AND table_name=? ORDER BY ordinal_position",
            (schema, table),
        ).fetchall()
    if profile.kind == "SQLite":
        if schema != "main":
            raise ValueError("SQLite uses the main schema.")
        return [
            (r[1], r[2])
            for r in db.execute("SELECT * FROM pragma_table_xinfo(?) WHERE hidden != 1", (table,))
        ]
    return [
        tuple(r)
        for r in db.execute(
            """SELECT column_name,data_type FROM information_schema.columns
        WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""",
            (schema, table),
        )
    ]


def inspect_columns(profile, schema, table, password=""):
    with connect(profile, password) as db:
        return columns_for(db, profile, schema, table)


class ConnectionStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def list(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "database_connections"):
                return []
            return [
                Connection(**json.loads(r[0]))
                for r in db.execute("SELECT profile_json FROM database_connections ORDER BY name")
            ]

    def save(self, profile):
        from dataclasses import replace

        if (
            not profile.name.strip()
            or not profile.database.strip()
            or profile.kind not in ("SQLite", "PostgreSQL", "DuckDB")
        ):
            raise ValueError("Enter a name, database and supported connection type.")
        if profile.kind == "PostgreSQL":
            _validate_postgres(profile)
        profile = replace(profile, connection_id=profile.connection_id or uuid4().hex)
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("""CREATE TABLE IF NOT EXISTS database_connections (
                connection_id TEXT PRIMARY KEY, name TEXT NOT NULL, profile_json TEXT NOT NULL)""")
            ensure_project_migrations(db)
            db.execute(
                "INSERT INTO database_connections VALUES (?,?,?) ON CONFLICT(connection_id) DO UPDATE SET name=excluded.name,profile_json=excluded.profile_json",
                (profile.connection_id, profile.name, json.dumps(asdict(profile))),
            )
        return profile

    def extraction_history(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "database_extracts"):
                return []
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM database_extracts ORDER BY created_at DESC,rowid DESC"
                )
            ]

    def extract(self, profile, schema, table, password="", *, refresh_source_id=None):
        """Take a stable read-only snapshot and retain schema and source provenance."""
        with execution_lease(self.project):
            if profile not in self.list():
                raise ValueError("Save the selected connection profile before extracting.")
            folder = self.project.workspace / "database"
            if folder.resolve().parent != self.project.workspace.resolve():
                raise ValueError("Snapshot folder must be inside the project.")
            folder.mkdir(exist_ok=True)
            path = folder / f"db-{uuid4().hex[:16]}.csv"
            created = False
            try:
                with connect(profile, password) as db:
                    fields = columns_for(db, profile, schema, table)
                    if not fields:
                        raise ValueError("Table or view does not exist or is inaccessible.")
                    columns = tuple(c[0] for c in fields)
                    if any(c != c.strip() or not c for c in columns):
                        raise ValueError(
                            "Column names must be nonempty and have no surrounding spaces."
                        )
                    target = qualified(profile, schema, table)
                    query = (
                        sql.SQL("SELECT {} FROM {}").format(
                            sql.SQL(",").join(map(sql.Identifier, columns)), target
                        )
                        if profile.kind == "PostgreSQL"
                        else f"SELECT {', '.join(map(identifier, columns))} FROM {target}"
                    )
                    cursor = db.execute(query)

                    def _format_row(row):
                        return [v.hex() if isinstance(v, bytes) else v for v in row]

                    with path.open("x", encoding="utf-8-sig", newline="") as stream:
                        created = True
                        records = (
                            iter(cursor.fetchone, None) if profile.kind == "DuckDB" else cursor
                        )
                        safe_columns, row_count = write_csv_rows(
                            stream, columns, (_format_row(row) for row in records)
                        )
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE IF NOT EXISTS database_extracts (
                        extract_id TEXT PRIMARY KEY, connection_id TEXT NOT NULL,
                        schema_name TEXT NOT NULL, table_name TEXT NOT NULL, source_id TEXT NOT NULL,
                        fingerprint TEXT NOT NULL, columns_json TEXT NOT NULL, row_count INTEGER NOT NULL,
                        created_at TEXT NOT NULL)""")
                    db.execute(
                        "CREATE INDEX IF NOT EXISTS idx_database_extracts_source_conn "
                        "ON database_extracts(source_id, connection_id)"
                    )
                    ensure_project_migrations(db)
                    if (
                        refresh_source_id
                        and not db.execute(
                            "SELECT 1 FROM database_extracts WHERE source_id=? AND connection_id=? AND schema_name=? AND table_name=?",
                            (refresh_source_id, profile.connection_id, schema, table),
                        ).fetchone()
                    ):
                        raise ValueError("Refresh must target an earlier extraction of this table.")
                    source = self.sources._save(
                        db,
                        path.resolve(),
                        ReadOptions(),
                        fingerprint(path),
                        safe_columns,
                        source_id=refresh_source_id,
                    )
                    from dataflow.storage.source_revisions import capture_revision
                    capture_revision(db, self.project, source)
                    db.execute("INSERT INTO revision_settings VALUES (?,1) ON CONFLICT(source_id) DO NOTHING", (source.source_id,))
                    db.execute(
                        "INSERT INTO database_extracts VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            uuid4().hex,
                            profile.connection_id,
                            schema,
                            table,
                            source.source_id,
                            source.fingerprint,
                            json.dumps(fields),
                            row_count,
                            _now(),
                        ),
                    )
                return source, row_count
            except Exception:
                if created:
                    path.unlink(missing_ok=True)
                raise

    def publish(self, profile, schema, table, source, password="", *, append=False):
        """Write one dataset in one database transaction. Never replace or drop a table."""
        with execution_lease(self.project):
            self.recover_interrupted()
            return self.publish_locked(profile, schema, table, source, password, append=append)

    def publish_locked(self, profile, schema, table, source, password="", *, append=False):
        publication_id = uuid4().hex
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("""CREATE TABLE IF NOT EXISTS database_publications (
                publication_id TEXT PRIMARY KEY, connection_id TEXT, source_id TEXT,
                schema_name TEXT, table_name TEXT, status TEXT, rows INTEGER, detail TEXT, created_at TEXT)""")
            db.execute(
                "INSERT INTO database_publications VALUES (?,?,?,?,?,'pending',NULL,NULL,?)",
                (publication_id, profile.connection_id, source.source_id, schema, table, _now()),
            )
        try:
            count = self._write(profile, schema, table, source, password, append=append)
        except Exception as exc:  # noqa: BLE001 - report operation failure
            detail = redact_secret(exc, password)
            with _connect(self.project.database_path) as db:
                db.execute(
                    "UPDATE database_publications SET status='failed',detail=? WHERE publication_id=?",
                    (detail, publication_id),
                )
            raise ValueError(detail) from None
        with _connect(self.project.database_path) as db:
            db.execute(
                "UPDATE database_publications SET status='completed',rows=? WHERE publication_id=?",
                (count, publication_id),
            )
        return count

    def recover_interrupted(self):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not sqlite_table_exists(db, "database_publications"):
                return 0
            return db.execute(
                "UPDATE database_publications SET status='unknown',detail=? WHERE status='pending'",
                ("Interrupted; inspect the destination before retrying.",),
            ).rowcount

    def publications(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "database_publications"):
                return []
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM database_publications ORDER BY created_at DESC,rowid DESC"
                )
            ]

    def _write(self, profile, schema, table, source, password="", *, append=False):
        if profile.kind in ("SQLite", "DuckDB") and Path(profile.database).resolve() in (
            self.project.database_path.resolve(),
            (self.project.workspace / "analytics.duckdb").resolve(),
        ):
            raise ValueError("DataFlow project metadata cannot be a database destination.")
        dataset = load_dataset(
            source.path,
            source.options,
            expected_fingerprint=source.fingerprint,
            expected_columns=source.columns,
        )
        with connect(profile, password, write=True) as db:
            target = qualified(profile, schema, table)
            fields = columns_for(db, profile, schema, table)
            if append and tuple(c[0] for c in fields) != dataset.columns:
                raise ValueError(
                    "Append requires an existing table with identical ordered column names."
                )
            if not append and fields:
                raise ValueError("Destination exists. Choose a new table or explicit append.")
            if profile.kind == "PostgreSQL":
                names = sql.SQL(",").join(map(sql.Identifier, dataset.columns))
                if not append:
                    definitions = sql.SQL(",").join(
                        sql.SQL("{} TEXT").format(sql.Identifier(c)) for c in dataset.columns
                    )
                    db.execute(sql.SQL("CREATE TABLE {} ({})").format(target, definitions))
                placeholders = sql.SQL(",").join(sql.Placeholder() for _ in dataset.columns)
                query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                    target, names, placeholders
                )
            else:
                names = ",".join(map(identifier, dataset.columns))
                if not append:
                    db.execute(
                        f"CREATE TABLE {target} ({','.join(identifier(c) + ' TEXT' for c in dataset.columns)})"
                    )
                query = f"INSERT INTO {target} ({names}) VALUES ({','.join('?' for _ in dataset.columns)})"
            cursor = db if profile.kind == "DuckDB" else db.cursor()
            if dataset.rows:
                cursor.executemany(
                    query,
                    (tuple(None if v is None else str(v) for v in r.values) for r in dataset.rows),
                )
        return len(dataset.rows)
