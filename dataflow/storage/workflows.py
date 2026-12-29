"""Version and publish workflow results as registered managed project sources."""

import json
import re
from dataclasses import asdict, dataclass, replace
from uuid import uuid4

from dataflow.engine.pipeline import PipelineCancelled
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.workflow import Node, evaluate
from dataflow.shared import write_csv_rows
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.lineage import _descriptor
from dataflow.storage.metadata import _connect, _now, ensure_project_migrations
from dataflow.storage.recovery import execution_lease
from dataflow.storage.sources import SourceStore, stored_source_path


@dataclass(frozen=True)
class WorkflowVersion:
    workflow_id: str
    version_id: str
    name: str
    version_no: int
    nodes: tuple[Node, ...]


class WorkflowStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def _schema(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS workflow_versions (
            version_id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, name TEXT NOT NULL,
            version_no INTEGER NOT NULL, nodes_json TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(workflow_id,version_no))""")
        db.execute("""CREATE TABLE IF NOT EXISTS workflow_runs (
            run_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES workflow_versions(version_id),
            created_at TEXT NOT NULL, status TEXT NOT NULL, logs_json TEXT NOT NULL,
            outputs_json TEXT NOT NULL, error TEXT)""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflow_runs_version_created "
            "ON workflow_runs(version_id, created_at)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS workflow_origins (
            source_id TEXT NOT NULL, fingerprint TEXT NOT NULL, rows_json TEXT NOT NULL,
            PRIMARY KEY(source_id,fingerprint))""")
        ensure_project_migrations(db)

    def list_versions(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "workflow_versions"):
                return []
            return [
                WorkflowVersion(
                    r["workflow_id"],
                    r["version_id"],
                    r["name"],
                    r["version_no"],
                    tuple(Node.decode(n) for n in json.loads(r["nodes_json"])),
                )
                for r in db.execute("SELECT * FROM workflow_versions ORDER BY name,version_no DESC")
            ]

    def save(self, name, nodes, workflow_id=None):
        name = name.strip()
        if not name or len(name) > 100:
            raise ValueError("Enter a workflow name of 1–100 characters.")
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("BEGIN IMMEDIATE")
            self._schema(db)
            sources = {s.source_id: s for s in self.sources.list_sources()}
            normalized = []
            for node in nodes:
                if node.kind == "source":
                    source = sources.get(node.params.get("source_id"))
                    if not source:
                        raise ValueError(f"{node.name}: select a registered source.")
                    params = {**node.params}
                    if not params.get("follow_latest"):
                        params.setdefault("revision", _descriptor(self.project, source))
                    else:
                        params.pop("revision", None)
                    node = replace(node, params=params)
                elif node.kind == "destination":
                    from dataflow.storage.connections import ConnectionStore

                    profiles = {p.connection_id: p for p in ConnectionStore(self.project).list()}
                    profile = profiles.get(node.params.get("connection_id"))
                    if not profile:
                        raise ValueError(f"{node.name}: select a saved connection.")
                    if set(node.params) - {
                        "connection_id",
                        "schema",
                        "table",
                        "append",
                        "connection_revision",
                    }:
                        raise ValueError(
                            "Destination parameters must not contain credentials or unsupported settings."
                        )
                    params = {**node.params, "connection_revision": asdict(profile)}
                    node = replace(node, params=params)
                normalized.append(node)
            evaluate(self.project, normalized, schema_only=True)
            if workflow_id:
                number = db.execute(
                    "SELECT max(version_no) FROM workflow_versions WHERE workflow_id=?",
                    (workflow_id,),
                ).fetchone()[0]
                if number is None:
                    raise ValueError("Workflow no longer exists.")
                number += 1
            else:
                workflow_id, number = uuid4().hex, 1
            version = WorkflowVersion(workflow_id, uuid4().hex, name, number, tuple(normalized))
            db.execute(
                "INSERT INTO workflow_versions VALUES (?,?,?,?,?,?)",
                (
                    version.version_id,
                    workflow_id,
                    name,
                    number,
                    json.dumps([asdict(n) for n in normalized], allow_nan=False),
                    _now(),
                ),
            )
        return version

    def history(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "workflow_runs"):
                return []
            return [
                {
                    **dict(r),
                    "logs": json.loads(r["logs_json"]),
                    "outputs": json.loads(r["outputs_json"]),
                }
                for r in db.execute(
                    "SELECT * FROM workflow_runs ORDER BY created_at DESC,rowid DESC"
                )
            ]

    def recover_interrupted(self):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not sqlite_table_exists(db, "workflow_runs"):
                return 0
            return db.execute(
                "UPDATE workflow_runs SET status='failed',error=? WHERE status IN ('running','publishing')",
                (
                    "Interrupted. Check local outputs and external publication records before retrying.",
                ),
            ).rowcount

    def run(self, version_id, *, passwords=None, is_cancelled=None, on_node=None):
        with execution_lease(self.project):
            self.recover_interrupted()
            from dataflow.storage.connections import ConnectionStore

            ConnectionStore(self.project).recover_interrupted()
            return self.run_locked(
                version_id, passwords=passwords, is_cancelled=is_cancelled, on_node=on_node
            )

    def run_locked(
        self,
        version_id,
        *,
        on_started=None,
        passwords=None,
        is_cancelled=None,
        on_node=None,
        source_overrides=None,
        on_error=None,
    ):
        version = next((v for v in self.list_versions() if v.version_id == version_id), None)
        if not version:
            raise ValueError("Select a saved workflow version.")
        run_id = uuid4().hex
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                "INSERT INTO workflow_runs VALUES (?,?,?,?,?,?,NULL)",
                (run_id, version_id, _now(), "running", "{}", "{}"),
            )
        created = []
        logs = {}
        try:
            if on_started:
                on_started(run_id)

            def record_node(key, log):
                logs[key] = log
                if on_node:
                    on_node(key, log)

            results = evaluate(
                self.project, version.nodes, is_cancelled=is_cancelled, on_node=record_node, source_overrides=source_overrides
            )
            if is_cancelled and is_cancelled():
                raise PipelineCancelled("Workflow cancelled before publication.")
            logs = {key: value.log for key, value in results.items()}
            folder = self.project.workspace / "workflows"
            if folder.resolve().parent != self.project.workspace.resolve():
                raise ValueError("Output folder must be inside the project.")
            folder.mkdir(exist_ok=True)
            outputs = {}
            with _connect(self.project.database_path) as db:
                self.sources._verify(db, write=True)
                db.execute("BEGIN IMMEDIATE")
                for index, node in enumerate(
                    n for n in version.nodes if n.kind in ("output", "destination")
                ):
                    result = results[node.node_id]
                    stem = re.sub(r"[^a-zA-Z0-9_-]", "-", node.name)[:24] or "output"
                    path = folder / f"{stem}-{run_id[:12]}-{index}.csv"
                    with path.open("x", encoding="utf-8-sig", newline="") as stream:
                        created.append(path)
                        safe_columns, _ = write_csv_rows(
                            stream,
                            result.dataset.columns,
                            (r.values for r in result.dataset.rows),
                        )
                    source = self.sources._save(
                        db, path.resolve(), ReadOptions(), fingerprint(path), safe_columns
                    )
                    db.execute(
                        "INSERT INTO workflow_origins VALUES (?,?,?)",
                        (
                            source.source_id,
                            source.fingerprint,
                            json.dumps([result.origins[r.source_row] for r in result.dataset.rows]),
                        ),
                    )
                    outputs[node.node_id] = {
                        "name": node.name,
                        "source_id": source.source_id,
                        "path": stored_source_path(self.project.workspace, path),
                        "rows": len(result.dataset.rows),
                    }
                    if node.kind == "destination":
                        outputs[node.node_id]["publication"] = "pending"
                db.execute(
                    "UPDATE workflow_runs SET status='publishing',logs_json=?,outputs_json=? WHERE run_id=?",
                    (json.dumps(logs, default=str), json.dumps(outputs), run_id),
                )
        except Exception as exc:
            if on_error:
                on_error(exc)
            for path in created:
                path.unlink(missing_ok=True)
            with _connect(self.project.database_path) as db:
                db.execute(
                    "UPDATE workflow_runs SET status=?,logs_json=?,error=? WHERE run_id=?",
                    (
                        "cancelled" if isinstance(exc, PipelineCancelled) else "failed",
                        json.dumps(logs, default=str),
                        str(exc),
                        run_id,
                    ),
                )
            raise

        # Local outputs committed together. Each external transaction has its own result.
        from dataflow.storage.connections import ConnectionStore

        connections = ConnectionStore(self.project)
        profiles = {c.connection_id: c for c in connections.list()}
        registered = {s.source_id: s for s in self.sources.list_sources()}
        failures = []
        for node in (n for n in version.nodes if n.kind == "destination"):
            output = outputs[node.node_id]
            params = node.params
            try:
                profile = profiles[params["connection_id"]]
                if params.get("connection_revision"):
                    revision = {"sslmode": "prefer", **params["connection_revision"]}
                    if asdict(profile) != revision:
                        raise ValueError("Destination connection changed during the workflow. Review the profile before retrying.")
                count = connections.publish_locked(
                    profile,
                    params["schema"],
                    params["table"],
                    registered[output["source_id"]],
                    (passwords or {}).get(profile.connection_id, ""),
                    append=params.get("append", False),
                )
                output.update(publication="completed", published_rows=count)
            except Exception as exc:  # noqa: BLE001 - report operation failure
                if on_error:
                    on_error(exc)
                output.update(publication="failed", error=str(exc))
                failures.append(f"{node.name}: {exc}")
            with _connect(self.project.database_path) as db:
                db.execute(
                    "UPDATE workflow_runs SET outputs_json=? WHERE run_id=?",
                    (json.dumps(outputs), run_id),
                )
        with _connect(self.project.database_path) as db:
            db.execute(
                "UPDATE workflow_runs SET status=?,error=? WHERE run_id=?",
                ("failed" if failures else "completed", "\n".join(failures) or None, run_id),
            )
        return run_id, results, outputs
