"""Immutable pipeline versions in the existing project metadata database."""

import json
from dataclasses import asdict, dataclass, field
from uuid import uuid4

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import Step, validate_pipeline
from dataflow.engine.readers import ReadOptions
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, _now, ensure_project_migrations
from dataflow.storage.sources import Source, SourceStore, stored_source_path


@dataclass(frozen=True)
class PipelineVersion:
    pipeline_id: str
    version_id: str
    name: str
    version_no: int
    source_id: str
    steps: tuple[Step, ...]
    created_at: str
    positions: dict = field(default_factory=dict)
    source_revision: Source | None = None

    def input_source(self, registered):
        revision = self.source_revision
        if revision is None:
            return registered
        if (
            registered is not None and revision.path != registered.path
            and not revision.path.exists()
            and revision.fingerprint == registered.fingerprint
            and revision.options == registered.options and revision.columns == registered.columns
        ):
            return registered
        return revision


class PipelineStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def _decode(self, row):
        fields = tuple(row.keys())
        revision = None
        if "source_revision_json" in fields and row["source_revision_json"] is not None:
            saved = json.loads(row["source_revision_json"])
            revision = Source(
                row["source_id"], self.project.workspace / saved["path"],
                ReadOptions(**saved["options"]),
                saved["fingerprint"], tuple(saved["columns"]), saved["overrides"],
            )
        return PipelineVersion(
            row["pipeline_id"],
            row["version_id"],
            row["name"],
            row["version_no"],
            row["source_id"],
            tuple(Step.from_dict(s) for s in json.loads(row["steps_json"])),
            row["created_at"],
            json.loads(row["layout_json"]) if "layout_json" in fields else {},
            revision,
        )

    def list_versions(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "pipeline_versions"):
                return []
            rows = db.execute(
                """SELECT p.pipeline_id,v.* FROM pipelines p JOIN pipeline_versions v
                ON p.pipeline_id=v.pipeline_id WHERE p.project_id=? ORDER BY p.name, v.version_no DESC""",
                (self.project.project_id,),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def save(self, name, source_id, steps, *, pipeline_id=None, positions=None, follow_source=False):
        name = name.strip()
        if not name or len(name) > 100:
            raise ProjectError("Enter a pipeline name between 1 and 100 characters.")
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("BEGIN IMMEDIATE")
            row = (
                db.execute(
                    "SELECT * FROM sources WHERE source_id=? AND project_id=?",
                    (source_id, self.project.project_id),
                ).fetchone()
                if sqlite_table_exists(db, "sources")
                else None
            )
            source = self.sources._decode(row) if row else None
            if source is None:
                raise ProjectError("Select a saved source in this project.")
            ordered, _ = validate_pipeline(Dataset.from_rows(source.columns, []), steps)
            if not ordered or not any(s.enabled for s in ordered):
                raise ProjectError("Add at least one enabled processing step.")
            revision = None if follow_source else source
            revision_json = (
                json.dumps({
                    **asdict(revision),
                    "path": stored_source_path(self.project.workspace, revision.path),
                }) if revision else None
            )
            db.execute("""CREATE TABLE IF NOT EXISTS pipelines (pipeline_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(project_id), name TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pipeline_versions (version_id TEXT PRIMARY KEY,
                pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id), name TEXT NOT NULL,
                version_no INTEGER NOT NULL, source_id TEXT NOT NULL REFERENCES sources(source_id),
                steps_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(pipeline_id,version_no))""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_pipeline_versions_pipeline_id "
                "ON pipeline_versions(pipeline_id)"
            )
            ensure_project_migrations(db)
            columns = {r[1] for r in db.execute("PRAGMA table_info(pipeline_versions)")}
            if "layout_json" not in columns:
                db.execute(
                    "ALTER TABLE pipeline_versions ADD COLUMN layout_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "source_revision_json" not in columns:
                db.execute("ALTER TABLE pipeline_versions ADD COLUMN source_revision_json TEXT")
            if pipeline_id:
                if not db.execute(
                    "SELECT 1 FROM pipelines WHERE pipeline_id=? AND project_id=?",
                    (pipeline_id, self.project.project_id),
                ).fetchone():
                    raise ProjectError("Pipeline no longer exists in this project.")
                db.execute("UPDATE pipelines SET name=? WHERE pipeline_id=?", (name, pipeline_id))
            else:
                pipeline_id = uuid4().hex
                db.execute(
                    "INSERT INTO pipelines VALUES (?,?,?)",
                    (pipeline_id, self.project.project_id, name),
                )
            version_no = db.execute(
                "SELECT COALESCE(MAX(version_no),0)+1 FROM pipeline_versions WHERE pipeline_id=?",
                (pipeline_id,),
            ).fetchone()[0]
            version_id, created = uuid4().hex, _now()
            db.execute(
                """INSERT INTO pipeline_versions
                (version_id,pipeline_id,name,version_no,source_id,steps_json,created_at,layout_json,source_revision_json)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    version_id,
                    pipeline_id,
                    name,
                    version_no,
                    source_id,
                    json.dumps([s.to_dict() for s in ordered]),
                    created,
                    json.dumps(positions or {}, allow_nan=False),
                    revision_json,
                ),
            )
        return PipelineVersion(
            pipeline_id, version_id, name, version_no, source_id, ordered, created, positions or {},
            revision,
        )
