"""Project-scoped source settings. Stage A databases are extended lazily and safely."""

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from dataflow.engine.readers import ReadOptions
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import (
    PROJECT_APP_ID,
    ProjectError,
    _check_identity,
    _connect,
    _now,
    ensure_project_migrations,
)


def stored_source_path(workspace, path):
    workspace = Path(workspace)
    path = Path(path)
    return path.relative_to(workspace).as_posix() if path.is_relative_to(workspace) else str(path)


@dataclass(frozen=True)
class Source:
    source_id: str
    path: Path
    options: ReadOptions
    fingerprint: str
    columns: tuple[str, ...]
    overrides: dict

    @property
    def title(self):
        section = self.options.sheet or self.options.table
        return f"{self.path.name} / {section}" if section else self.path.name


class SourceStore:
    def __init__(self, project):
        self.project = project

    def _verify(self, db, *, write=False):
        _check_identity(db, PROJECT_APP_ID)
        row = db.execute("SELECT project_id, archived_at FROM projects").fetchone()
        if row is None or row["project_id"] != self.project.project_id:
            raise ProjectError("This workspace contains a different project.")
        if write and row["archived_at"]:
            raise ProjectError("Restore the project before changing source settings.")

    def _decode(self, row):
        return Source(
            row["source_id"],
            self.project.workspace / row["path"],
            ReadOptions(**json.loads(row["read_options"])),
            row["fingerprint"],
            tuple(json.loads(row["columns_json"])),
            json.loads(row["overrides_json"]),
        )

    def list_sources(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self._verify(db)
            if not sqlite_table_exists(db, "sources"):
                return []
            rows = db.execute(
                "SELECT * FROM sources WHERE project_id=? ORDER BY updated_at DESC, source_id",
                (self.project.project_id,),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def save(self, path, options, digest, columns, *, source_id=None):
        path = Path(path).resolve()
        with _connect(self.project.database_path) as db:
            self._verify(db, write=True)
            return self._save(db, path, options, digest, columns, source_id=source_id)

    def _save(self, db, path, options, digest, columns, *, source_id=None):
        """Register a source within the caller's project transaction."""
        from dataflow.storage.schema_history import record_revision
        db.execute("""CREATE TABLE IF NOT EXISTS sources (
                source_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(project_id),
                path TEXT NOT NULL, format TEXT NOT NULL, read_options TEXT NOT NULL,
                fingerprint TEXT NOT NULL, columns_json TEXT NOT NULL,
                overrides_json TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_sources_project_id ON sources(project_id)")
        ensure_project_migrations(db)
        existing = (
            db.execute(
                "SELECT * FROM sources WHERE source_id=? AND project_id=?",
                (source_id, self.project.project_id),
            ).fetchone()
            if source_id
            else None
        )
        if source_id and existing is None:
            raise ProjectError("This source is no longer registered.")
        source_id = source_id or uuid4().hex
        overrides = {}
        if existing:
            record_revision(db, self._decode(existing))
            overrides = {
                key: value
                for key, value in json.loads(existing["overrides_json"]).items()
                if key in columns
            }
        db.execute(
            """INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET path=excluded.path, format=excluded.format,
                read_options=excluded.read_options, fingerprint=excluded.fingerprint,
                columns_json=excluded.columns_json, overrides_json=excluded.overrides_json,
                updated_at=excluded.updated_at""",
            (
                source_id,
                self.project.project_id,
                stored_source_path(self.project.workspace, path),
                path.suffix.lower()[1:],
                json.dumps(options.to_dict()),
                digest,
                json.dumps(columns),
                json.dumps(overrides),
                _now(),
            ),
        )
        source = self._decode(
            db.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
        )
        record_revision(db, source)
        from dataflow.storage.source_revisions import capture_if_enabled

        capture_if_enabled(db, self.project, source)
        return source

    def save_overrides(self, source, overrides):
        from dataclasses import replace

        from dataflow.storage.schema_history import record_revision
        if set(overrides) - set(source.columns):
            raise ProjectError("Type settings must refer to saved source columns.")
        with _connect(self.project.database_path) as db:
            self._verify(db, write=True)
            cursor = db.execute(
                """UPDATE sources SET overrides_json=?, updated_at=?
                WHERE source_id=? AND project_id=? AND fingerprint=? AND json(json_set(read_options,'$.table',json_extract(read_options,'$.table')))=json(?) AND path IN (?,?)""",
                (
                    json.dumps(overrides),
                    _now(),
                    source.source_id,
                    self.project.project_id,
                    source.fingerprint,
                    json.dumps(source.options.to_dict()),
                    str(source.path),
                    stored_source_path(self.project.workspace, source.path),
                ),
            )
            if cursor.rowcount != 1:
                raise ProjectError("Source settings changed. Reload the source first.")
            record_revision(db, source)
            record_revision(db, replace(source, overrides=overrides))
            from dataflow.storage.source_revisions import capture_if_enabled

            capture_if_enabled(db, self.project, replace(source, overrides=overrides))
