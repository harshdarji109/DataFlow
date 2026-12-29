"""Local project metadata and a catalog of known workspaces."""

import json
import re
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from dataflow.shared import atomic_write_file
from dataflow.storage.db_utils import (
    duckdb_table_exists,
    ensure_sqlite_migrations,
    sqlite_table_exists,
)

PROJECT_DB = "project.sqlite"
PROJECT_APP_ID = 0x44464C57
CATALOG_APP_ID = 0x44464354
SCHEMA_VERSION = 1

_PROJECT_INDEX_STATEMENTS = (
    ("sources", "CREATE INDEX IF NOT EXISTS idx_sources_project_id ON sources(project_id)"),
    (
        "pipeline_versions",
        "CREATE INDEX IF NOT EXISTS idx_pipeline_versions_pipeline_id ON pipeline_versions(pipeline_id)",
    ),
    (
        "workflow_runs",
        "CREATE INDEX IF NOT EXISTS idx_workflow_runs_version_created ON workflow_runs(version_id, created_at)",
    ),
    (
        "trigger_events",
        "CREATE INDEX IF NOT EXISTS idx_trigger_events_status_next ON trigger_events(status, next_at)",
    ),
    (
        "managed_revisions",
        "CREATE INDEX IF NOT EXISTS idx_managed_revisions_source_captured ON managed_revisions(source_id, captured_at)",
    ),
    (
        "database_extracts",
        "CREATE INDEX IF NOT EXISTS idx_database_extracts_source_conn ON database_extracts(source_id, connection_id)",
    ),
)

CATALOG_MIGRATIONS = (("0001_catalog_baseline", None),)


def ensure_project_indexes(db):
    """Create secondary indexes for existing project tables without failing on lazy ones."""
    for table, statement in _PROJECT_INDEX_STATEMENTS:
        if sqlite_table_exists(db, table):
            db.execute(statement)


PROJECT_MIGRATIONS = (("0001_project_baseline", ensure_project_indexes),)


def ensure_project_migrations(db):
    """Idempotently record project migrations and ensure indexes on existing tables."""
    ensure_sqlite_migrations(db, PROJECT_MIGRATIONS)
    ensure_project_indexes(db)


class ProjectError(RuntimeError):
    """A project operation could not be completed safely."""


@dataclass(frozen=True)
class Project:
    project_id: str
    name: str
    description: str
    workspace: Path
    created_at: str
    updated_at: str
    archived_at: str | None = None
    error: str | None = None

    @property
    def archived(self):
        return self.archived_at is not None

    @property
    def available(self):
        return self.error is None

    @property
    def database_path(self):
        return self.workspace / PROJECT_DB


def validate_project_fields(name, description=""):
    name = name.strip()
    description = description.strip()
    if not name or len(name) > 100:
        raise ProjectError("Enter a project name between 1 and 100 characters.")
    if any(ord(char) < 32 for char in name):
        raise ProjectError("Enter a project name on one line.")
    if len(description) > 1000:
        raise ProjectError("Keep the description within 1,000 characters.")
    return name, description


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def _connect(path, *, mode="rw", wal=True):
    uri = Path(path).resolve().as_uri() + f"?mode={mode}"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        if mode == "rw" and wal:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
        with connection:
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
    finally:
        connection.close()


def _check_identity(connection, expected):
    app_id = connection.execute("PRAGMA application_id").fetchone()[0]
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if app_id != expected or version != SCHEMA_VERSION:
        raise ProjectError("This database is not a supported DataFlow database.")


def _relativize_value(value, previous_workspace):
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if path.is_relative_to(previous_workspace):
        return path.relative_to(previous_workspace).as_posix()
    return None


def _relativize_source_paths(project, previous_workspace):
    previous_workspace = Path(previous_workspace)
    with _connect(project.database_path) as db:
        db.execute("BEGIN IMMEDIATE")
        ensure_project_migrations(db)
        if sqlite_table_exists(db, "sources"):
            columns = {row["name"] for row in db.execute("PRAGMA table_info(sources)")}
            if "path" in columns:
                for source_id, value in db.execute("SELECT source_id,path FROM sources").fetchall():
                    updated = _relativize_value(value, previous_workspace)
                    if updated is not None:
                        db.execute("UPDATE sources SET path=? WHERE source_id=?", (updated, source_id))
        if sqlite_table_exists(db, "pipeline_versions"):
            columns = {row["name"] for row in db.execute("PRAGMA table_info(pipeline_versions)")}
            if "source_revision_json" in columns:
                rows = db.execute(
                    "SELECT version_id,source_revision_json FROM pipeline_versions "
                    "WHERE source_revision_json IS NOT NULL"
                ).fetchall()
                for version_id, value in rows:
                    revision = json.loads(value)
                    updated = _relativize_value(revision.get("path"), previous_workspace)
                    if updated is not None:
                        revision["path"] = updated
                        db.execute(
                            "UPDATE pipeline_versions SET source_revision_json=? WHERE version_id=?",
                            (json.dumps(revision), version_id),
                        )
        if sqlite_table_exists(db, "workflow_versions"):
            for version_id, nodes_json in db.execute(
                "SELECT version_id,nodes_json FROM workflow_versions"
            ).fetchall():
                nodes = json.loads(nodes_json)
                changed = False
                for node in nodes:
                    if node.get("kind") == "source":
                        revision = (node.get("params") or {}).get("revision")
                        if isinstance(revision, dict):
                            updated = _relativize_value(revision.get("path"), previous_workspace)
                            if updated is not None:
                                revision["path"] = updated
                                changed = True
                if changed:
                    db.execute(
                        "UPDATE workflow_versions SET nodes_json=? WHERE version_id=?",
                        (json.dumps(nodes, allow_nan=False), version_id),
                    )
        if sqlite_table_exists(db, "import_batches"):
            for batch_id, manifest_json in db.execute(
                "SELECT batch_id,manifest_json FROM import_batches"
            ).fetchall():
                manifest = json.loads(manifest_json)
                changed = False
                for entry in manifest.get("inputs", []):
                    updated = _relativize_value(entry.get("path"), previous_workspace)
                    if updated is not None:
                        entry["path"] = updated
                        changed = True
                if changed:
                    db.execute(
                        "UPDATE import_batches SET manifest_json=? WHERE batch_id=?",
                        (json.dumps(manifest, sort_keys=True, ensure_ascii=False), batch_id),
                    )
        if sqlite_table_exists(db, "managed_revisions"):
            for rev_id, original_path, managed_path in db.execute(
                "SELECT revision_id,original_path,managed_path FROM managed_revisions"
            ).fetchall():
                new_orig = _relativize_value(original_path, previous_workspace)
                new_managed = _relativize_value(managed_path, previous_workspace)
                if new_orig is not None or new_managed is not None:
                    db.execute(
                        "UPDATE managed_revisions SET original_path=?,managed_path=? WHERE revision_id=?",
                        (new_orig or original_path, new_managed or managed_path, rev_id),
                    )
        if sqlite_table_exists(db, "file_triggers"):
            for trigger_id, def_json in db.execute(
                "SELECT trigger_id,definition_json FROM file_triggers"
            ).fetchall():
                definition = json.loads(def_json)
                updated = _relativize_value(definition.get("path"), previous_workspace)
                if updated is not None:
                    definition["path"] = updated
                    db.execute(
                        "UPDATE file_triggers SET definition_json=? WHERE trigger_id=?",
                        (json.dumps(definition), trigger_id),
                    )
        if sqlite_table_exists(db, "trigger_events"):
            for event_id, value in db.execute("SELECT event_id,path FROM trigger_events").fetchall():
                updated = _relativize_value(value, previous_workspace)
                if updated is not None:
                    db.execute(
                        "UPDATE trigger_events SET path=? WHERE event_id=?", (updated, event_id)
                    )
        if sqlite_table_exists(db, "join_lineage"):
            for source_id, fp, payload_json in db.execute(
                "SELECT source_id,fingerprint,payload_json FROM join_lineage"
            ).fetchall():
                payload = json.loads(payload_json)
                changed = False
                for entry in payload.get("inputs", []):
                    updated = _relativize_value(entry.get("path"), previous_workspace)
                    if updated is not None:
                        entry["path"] = updated
                        changed = True
                if changed:
                    db.execute(
                        "UPDATE join_lineage SET payload_json=? WHERE source_id=? AND fingerprint=?",
                        (json.dumps(payload), source_id, fp),
                    )
        if sqlite_table_exists(db, "restored_run_sources"):
            for source_id, parent_json in db.execute(
                "SELECT source_id,parent_json FROM restored_run_sources"
            ).fetchall():
                parent = json.loads(parent_json)
                updated = _relativize_value(parent.get("path"), previous_workspace)
                if updated is not None:
                    parent["path"] = updated
                    db.execute(
                        "UPDATE restored_run_sources SET parent_json=? WHERE source_id=?",
                        (json.dumps(parent, default=str, ensure_ascii=False, allow_nan=False), source_id),
                    )
        if sqlite_table_exists(db, "workflow_origins"):
            for source_id, fp, rows_json in db.execute(
                "SELECT source_id,fingerprint,rows_json FROM workflow_origins"
            ).fetchall():
                rows = json.loads(rows_json)
                changed = False
                for links in rows:
                    for link in links:
                        if isinstance(link, list) and link and isinstance(link[0], dict):
                            updated = _relativize_value(link[0].get("path"), previous_workspace)
                            if updated is not None:
                                link[0]["path"] = updated
                                changed = True
                if changed:
                    db.execute(
                        "UPDATE workflow_origins SET rows_json=? WHERE source_id=? AND fingerprint=?",
                        (json.dumps(rows), source_id, fp),
                    )
    joins_dir = project.workspace / "joins"
    if joins_dir.is_dir() and not joins_dir.is_symlink():
        for manifest in joins_dir.glob("join-*.json"):
            if manifest.is_symlink():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                changed = False
                for key in ("left", "right"):
                    updated = _relativize_value(data.get(key), previous_workspace)
                    if updated is not None:
                        data[key] = updated
                        changed = True
                if changed:
                    payload = json.dumps(data, ensure_ascii=False, indent=2, default=str)
                    atomic_write_file(
                        manifest,
                        lambda temp, text=payload: temp.write_text(text, encoding="utf-8"),
                        overwrite=True,
                        error_cls=ProjectError,
                    )
            except (OSError, ValueError):
                continue
    from dataflow.storage.analytics import AnalyticsStore

    analytics = AnalyticsStore(project)
    if analytics.path.exists():
        with analytics.connect(write=True) as ddb:
            if duckdb_table_exists(ddb, "runs"):
                for run_id, source_json in ddb.execute(
                    "SELECT run_id,source_json FROM runs WHERE source_json IS NOT NULL"
                ).fetchall():
                    source = json.loads(source_json)
                    updated = _relativize_value(source.get("path"), previous_workspace)
                    if updated is not None:
                        source["path"] = updated
                        ddb.execute(
                            "UPDATE runs SET source_json=? WHERE run_id=?",
                            [json.dumps(source, default=str, ensure_ascii=False, allow_nan=False), run_id],
                        )
            if duckdb_table_exists(ddb, "lineage_exports"):
                for rowid, export_path in ddb.execute(
                    "SELECT rowid,path FROM lineage_exports"
                ).fetchall():
                    updated = _relativize_value(export_path, previous_workspace)
                    if updated is not None:
                        ddb.execute(
                            "UPDATE lineage_exports SET path=? WHERE rowid=?",
                            [updated, rowid],
                        )


class ProjectStore:
    """Persist project metadata in each workspace and discovery information in a catalog.

    The per-project database is authoritative. The catalog caches the name only
    so a moved or unavailable workspace remains identifiable in the project list.
    """

    def __init__(self, catalog_path):
        self.catalog_path = Path(catalog_path).expanduser().resolve()
        self.catalog_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.catalog_path.exists():

            def init_catalog(temp_path):
                with _connect(temp_path, mode="rw", wal=False) as db:
                    db.executescript(
                        """
                        CREATE TABLE registered_projects (
                            project_id TEXT PRIMARY KEY,
                            workspace TEXT NOT NULL UNIQUE,
                            name TEXT NOT NULL
                        );
                        CREATE TABLE preference (
                            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                            active_id TEXT REFERENCES registered_projects(project_id)
                        );
                        INSERT INTO preference VALUES (1, NULL);
                        """
                    )
                    db.execute(f"PRAGMA application_id = {CATALOG_APP_ID}")
                    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    ensure_sqlite_migrations(db, CATALOG_MIGRATIONS)

            atomic_write_file(
                self.catalog_path, init_catalog, overwrite=False, error_cls=ProjectError
            )
        with _connect(self.catalog_path) as db:
            _check_identity(db, CATALOG_APP_ID)
            ensure_sqlite_migrations(db, CATALOG_MIGRATIONS)

    @staticmethod
    def read_project(database_path):
        path = Path(database_path).expanduser().resolve()
        if path.name.lower() != PROJECT_DB or not path.is_file():
            raise ProjectError("Select the project.sqlite file inside a DataFlow workspace.")
        try:
            with _connect(path, mode="ro") as db:
                _check_identity(db, PROJECT_APP_ID)
                rows = db.execute(
                    """SELECT project_id, name, description, created_at, updated_at, archived_at
                       FROM projects"""
                ).fetchall()
                if len(rows) != 1:
                    raise ProjectError("The project database must contain one project.")
                row = rows[0]
                return Project(workspace=path.parent, **dict(row))
        except sqlite3.Error as exc:
            raise ProjectError(f"Could not read the project database: {exc}") from exc

    def create_project(self, name, description, parent):
        name, description = validate_project_fields(name, description)
        project_id = uuid4().hex
        parent = Path(parent).expanduser().resolve()
        # Only an explicitly chosen parent is created; existing folders are not replaced.
        parent.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", name).strip("-")[:45] or "Project"
        workspace = parent / f"{slug}-{project_id[:8]}"
        workspace.mkdir(exist_ok=False)
        path = workspace / PROJECT_DB
        now = _now()
        try:

            def init_project(temp_path):
                with _connect(temp_path, mode="rw", wal=False) as db:
                    db.execute(
                        """CREATE TABLE projects (
                            project_id TEXT PRIMARY KEY,
                            name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
                            description TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            archived_at TEXT
                        )"""
                    )
                    db.execute(
                        "INSERT INTO projects VALUES (?, ?, ?, ?, ?, NULL)",
                        (project_id, name, description, now, now),
                    )
                    db.execute(f"PRAGMA application_id = {PROJECT_APP_ID}")
                    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    ensure_project_migrations(db)

            atomic_write_file(path, init_project, overwrite=False, error_cls=ProjectError)
        except BaseException:
            shutil.rmtree(workspace, ignore_errors=True)
            raise
        project = self.register_existing(path)
        return self.activate(project.project_id)

    def register_existing(self, database_path):
        """Register a valid existing project, including a project moved to a new folder."""
        project = self.read_project(database_path)
        with _connect(self.catalog_path) as db:
            old = db.execute(
                "SELECT workspace FROM registered_projects WHERE project_id = ?",
                (project.project_id,),
            ).fetchone()
            if old:
                old_path = Path(old["workspace"])
                if (
                    old_path != project.workspace
                    and (old_path / PROJECT_DB).exists()
                ):
                    raise ProjectError(
                        "A copy of this project is already registered. "
                        "Open that workspace instead of registering two copies of the same project."
                    )
            conflict = db.execute(
                "SELECT project_id FROM registered_projects WHERE workspace = ?",
                (str(project.workspace),),
            ).fetchone()
            if conflict and conflict["project_id"] != project.project_id:
                raise ProjectError("This workspace path belongs to a different registered project.")
            if old and old_path != project.workspace:
                _relativize_source_paths(project, old_path)
            db.execute(
                """INSERT INTO registered_projects(project_id, workspace, name)
                   VALUES (?, ?, ?)
                   ON CONFLICT(project_id) DO UPDATE SET
                     workspace = excluded.workspace, name = excluded.name""",
                (project.project_id, str(project.workspace), project.name),
            )
        return project

    def _registered(self, project_id):
        with _connect(self.catalog_path) as db:
            row = db.execute(
                "SELECT * FROM registered_projects WHERE project_id = ?", (project_id,)
            ).fetchone()
        if row is None:
            raise ProjectError("The selected project is not registered.")
        return row

    def get(self, project_id):
        row = self._registered(project_id)
        project = self.read_project(Path(row["workspace"]) / PROJECT_DB)
        if project.project_id != project_id:
            raise ProjectError("The workspace contains a different project.")
        return project

    def list_projects(self):
        with _connect(self.catalog_path) as db:
            rows = db.execute("SELECT * FROM registered_projects ORDER BY name").fetchall()
        projects = []
        for row in rows:
            try:
                project = self.read_project(Path(row["workspace"]) / PROJECT_DB)
                if project.project_id != row["project_id"]:
                    raise ProjectError("The workspace contains a different project.")
            except (ProjectError, OSError) as exc:
                project = Project(
                    project_id=row["project_id"],
                    name=row["name"],
                    description="",
                    workspace=Path(row["workspace"]),
                    created_at="",
                    updated_at="",
                    error=str(exc),
                )
            projects.append(project)
        return sorted(projects, key=lambda item: (item.name.casefold(), item.project_id))

    def active_project_id(self) -> str | None:
        with _connect(self.catalog_path, mode="ro") as db:
            row = db.execute("SELECT active_id FROM preference WHERE singleton = 1").fetchone()
        return row["active_id"] if row else None

    def active_project(self):
        active_id = self.active_project_id()
        if active_id is None:
            return None
        try:
            project = self.get(active_id)
        except (ProjectError, OSError):
            self.close_project()
            return None
        if project.archived:
            self.close_project()
            return None
        return project

    def activate(self, project_id):
        project = self.get(project_id)
        if project.archived:
            raise ProjectError("Restore this archived project before opening it.")
        with _connect(self.catalog_path) as db:
            db.execute("UPDATE preference SET active_id = ? WHERE singleton = 1", (project_id,))
        return project

    def close_project(self):
        with _connect(self.catalog_path) as db:
            db.execute("UPDATE preference SET active_id = NULL WHERE singleton = 1")

    def update_project(self, project_id, name, description):
        name, description = validate_project_fields(name, description)
        project = self.get(project_id)
        if project.archived:
            raise ProjectError("Restore this project before editing it.")
        with _connect(project.database_path) as db:
            _check_identity(db, PROJECT_APP_ID)
            ensure_project_migrations(db)
            cursor = db.execute(
                """UPDATE projects SET name = ?, description = ?, updated_at = ?
                   WHERE project_id = ? AND archived_at IS NULL""",
                (name, description, _now(), project_id),
            )
            if cursor.rowcount != 1:
                raise ProjectError("The project changed. Refresh and try again.")
        with _connect(self.catalog_path) as db:
            db.execute(
                "UPDATE registered_projects SET name = ? WHERE project_id = ?", (name, project_id)
            )
        return self.get(project_id)

    def set_archived(self, project_id, archived):
        project = self.get(project_id)
        if project.archived == archived:
            return project
        now = _now()
        with _connect(project.database_path) as db:
            _check_identity(db, PROJECT_APP_ID)
            ensure_project_migrations(db)
            cursor = db.execute(
                "UPDATE projects SET archived_at = ?, updated_at = ? WHERE project_id = ?",
                (now if archived else None, now, project_id),
            )
            if cursor.rowcount != 1:
                raise ProjectError("The project changed. Refresh and try again.")
        if archived:
            with _connect(self.catalog_path) as db:
                db.execute(
                    "UPDATE preference SET active_id = NULL WHERE active_id = ?", (project_id,)
                )
        return self.get(project_id)

