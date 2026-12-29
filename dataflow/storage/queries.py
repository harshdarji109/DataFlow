"""Project-local saved SQL and execution history."""

import json
from dataclasses import dataclass
from uuid import uuid4

from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, _now, ensure_project_migrations
from dataflow.storage.sources import SourceStore


@dataclass(frozen=True)
class SavedQuery:
    query_id: str
    name: str | None
    sql: str
    selection: tuple[tuple[str, str], ...]
    created_at: str
    status: str
    error: str | None


class QueryStore:
    def __init__(self, project):
        self.project = project

    def list(self):
        with _connect(self.project.database_path, mode="ro") as db:
            SourceStore(self.project)._verify(db)
            if not sqlite_table_exists(db, "sql_queries"):
                return []
            rows = db.execute(
                "SELECT * FROM sql_queries WHERE name IS NOT NULL ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            rows.extend(
                db.execute(
                    "SELECT * FROM sql_queries WHERE name IS NULL ORDER BY created_at DESC, rowid DESC LIMIT 100"
                ).fetchall()
            )
        return [
            SavedQuery(
                r["query_id"],
                r["name"],
                r["sql"],
                tuple(tuple(item) for item in json.loads(r["selection_json"])),
                r["created_at"],
                r["status"],
                r["error"],
            )
            for r in rows
        ]

    def _write(self, name, sql, selection, status, error=None):
        with _connect(self.project.database_path) as db:
            SourceStore(self.project)._verify(db, write=True)
            db.execute("""CREATE TABLE IF NOT EXISTS sql_queries (
                query_id TEXT PRIMARY KEY, name TEXT UNIQUE, sql TEXT NOT NULL,
                selection_json TEXT NOT NULL, created_at TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT)""")
            ensure_project_migrations(db)
            db.execute(
                """INSERT INTO sql_queries VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET sql=excluded.sql, selection_json=excluded.selection_json,
                created_at=excluded.created_at, status=excluded.status, error=excluded.error""",
                (
                    uuid4().hex,
                    name,
                    sql,
                    json.dumps(selection),
                    _now(),
                    status,
                    error,
                ),
            )

    def save(self, name, sql, selection):
        name = name.strip()
        if not name or len(name) > 100 or not sql.strip():
            raise ProjectError("Enter a query and a name of 1–100 characters.")
        self._write(name, sql, selection, "saved")

    def record(self, sql, selection, status, error=None):
        self._write(None, sql, selection, status, error)
