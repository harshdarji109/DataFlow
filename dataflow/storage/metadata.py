"""Local project metadata and a catalog of known workspaces."""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

PROJECT_DB = "project.sqlite"
PROJECT_APP_ID = 0x44464C57
CATALOG_APP_ID = 0x44464354
SCHEMA_VERSION = 1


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
def _connect(path, *, mode="rw"):
    uri = Path(path).resolve().as_uri() + f"?mode={mode}"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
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


def _relativize_source_paths(project, previous_workspace):
    with _connect(project.database_path) as db:
        db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(sources)")}
        if "path" in columns:
            for source_id, value in db.execute("SELECT source_id,path FROM sources").fetchall():
                path = Path(value)
                if path.is_relative_to(previous_workspace):
                    db.execute("UPDATE sources SET path=? WHERE source_id=?", (
                        str(path.relative_to(previous_workspace)), source_id,
                    ))
        columns = {row["name"] for row in db.execute("PRAGMA table_info(pipeline_versions)")}
        if "source_revision_json" in columns:
            rows = db.execute(
                "SELECT version_id,source_revision_json FROM pipeline_versions "
                "WHERE source_revision_json IS NOT NULL"
            ).fetchall()
            for version_id, value in rows:
                revision = json.loads(value)
                path = Path(revision["path"])
                if path.is_relative_to(previous_workspace):
                    revision["path"] = str(path.relative_to(previous_workspace))
                    db.execute(
                        "UPDATE pipeline_versions SET source_revision_json=? WHERE version_id=?",
                        (json.dumps(revision), version_id),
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
            # Reserve the filename exclusively before creating tables.
            self.catalog_path.touch(exist_ok=False)
            with _connect(self.catalog_path) as db:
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
        with _connect(self.catalog_path) as db:
            _check_identity(db, CATALOG_APP_ID)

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
        path.touch(exist_ok=False)
        now = _now()
        with _connect(path) as db:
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

    def active_project(self):
        with _connect(self.catalog_path) as db:
            row = db.execute("SELECT active_id FROM preference WHERE singleton = 1").fetchone()
        active_id = row["active_id"]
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

