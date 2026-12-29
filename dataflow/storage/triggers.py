"""Persistent stable-file triggers, revision claims and bounded attempt history."""

import fnmatch
import json
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from dataflow.engine.dataset import load_dataset
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, ensure_project_migrations
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import execution_lease
from dataflow.storage.schedules import utc_text
from dataflow.storage.sources import SourceStore, stored_source_path
from dataflow.storage.workflows import WorkflowStore

_MANAGED_FOLDERS = (
    "trigger-inputs",
    "workflows",
    "scheduled-reports",
    "revisions",
    "database",
    "joins",
    "restored",
    "imports",
)


def _is_managed_workspace_path(project, path):
    resolved = path.resolve()
    ws = project.workspace.resolve()
    if resolved == ws:
        return True
    db_path = project.database_path.resolve()
    if resolved in (
        db_path,
        Path(str(db_path) + "-wal"),
        Path(str(db_path) + "-shm"),
        Path(str(db_path) + "-journal"),
    ):
        return True
    duck_path = (project.workspace / "analytics.duckdb").resolve()
    if resolved in (
        duck_path,
        Path(str(duck_path) + ".wal"),
        Path(str(duck_path) + ".tmp"),
    ):
        return True
    if resolved == (project.workspace / ".execution.lock").resolve():
        return True
    return any(
        resolved.is_relative_to((project.workspace / folder).resolve())
        for folder in _MANAGED_FOLDERS
    )


@dataclass(frozen=True)
class FileTrigger:
    version_id: str
    source_id: str
    path: str
    workflow: bool = False
    folder: bool = False
    pattern: str = "*"
    stable_seconds: int = 5
    retries: int = 1
    backoff_seconds: int = 30
    report: str = ""
    notify: bool = True
    enabled: bool = True
    trigger_id: str = ""
    options: dict | None = None
    suffix: str = ""


def source_slots(project, version_id, workflow):
    versions = (
        WorkflowStore(project).list_versions()
        if workflow
        else PipelineStore(project).list_versions()
    )
    version = next((v for v in versions if v.version_id == version_id), None)
    if not version:
        raise ProjectError("Choose a saved workflow or pipeline version.")
    ids = (
        {n.params["source_id"] for n in version.nodes if n.kind == "source"}
        if workflow
        else {version.source_id}
    )
    return [s for s in SourceStore(project).list_sources() if s.source_id in ids]


class TriggerStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def _schema(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS file_triggers (
            trigger_id TEXT PRIMARY KEY, definition_json TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS trigger_observations (
            trigger_id TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL,
            modified INTEGER NOT NULL, stable_since TEXT NOT NULL,
            PRIMARY KEY(trigger_id,path))""")
        db.execute("""CREATE TABLE IF NOT EXISTS trigger_events (
            event_id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL REFERENCES file_triggers(trigger_id),
            path TEXT NOT NULL, fingerprint TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            status TEXT NOT NULL, next_at TEXT NOT NULL, attempts INTEGER NOT NULL,
            created_at TEXT NOT NULL, detail TEXT,
            UNIQUE(trigger_id,path,fingerprint))""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_trigger_events_status_next "
            "ON trigger_events(status, next_at)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS trigger_attempts (
            attempt_id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES trigger_events(event_id),
            number INTEGER NOT NULL, started_at TEXT NOT NULL, status TEXT NOT NULL,
            run_id TEXT, detail TEXT, finished_at TEXT, UNIQUE(event_id,number))""")
        ensure_project_migrations(db)

    def list(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "file_triggers"):
                return []
            return [
                FileTrigger(**json.loads(r[0]))
                for r in db.execute("SELECT definition_json FROM file_triggers ORDER BY rowid")
            ]

    def save(self, trigger):
        source = next(
            (
                s
                for s in source_slots(self.project, trigger.version_id, trigger.workflow)
                if s.source_id == trigger.source_id
            ),
            None,
        )
        if source is None:
            raise ProjectError("Choose a source slot from the selected version.")
        if not trigger.path.strip():
            raise ProjectError("Enter an incoming file or folder path.")
        raw_path = Path(trigger.path).expanduser()
        probe = raw_path if raw_path.is_absolute() else (self.project.workspace / raw_path)
        if raw_path.is_symlink() or probe.is_symlink():
            raise ProjectError(
                "Choose an incoming location outside DataFlow-managed result folders."
            )
        path = probe.resolve()
        if _is_managed_workspace_path(self.project, path):
            raise ProjectError(
                "Choose an incoming location outside DataFlow-managed result folders."
            )
        if trigger.folder and not path.is_dir():
            raise ProjectError("Choose an existing input folder.")
        if not trigger.folder and path.is_dir():
            raise ProjectError("Choose a file path.")
        if trigger.folder and (
            not trigger.pattern or "/" in trigger.pattern or chr(92) in trigger.pattern
        ):
            raise ProjectError("Enter a filename pattern, such as *.csv.")
        if (
            not 2 <= trigger.stable_seconds <= 3600
            or not 0 <= trigger.retries <= 5
            or not 1 <= trigger.backoff_seconds <= 3600
        ):
            raise ProjectError("Invalid stability or retry settings.")
        if trigger.report not in ("", "html", "pdf"):
            raise ProjectError("Choose a supported report format.")
        suffix = source.path.suffix.lower()
        if not trigger.folder and path.suffix.lower() != suffix:
            raise ProjectError("Incoming file must match the selected source file format.")
        saved = replace(
            trigger,
            trigger_id=uuid4().hex,
            path=stored_source_path(self.project.workspace, path),
            options=source.options.to_dict(),
            suffix=suffix,
        )
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            self._schema(db)
            db.execute(
                "INSERT INTO file_triggers VALUES (?,?)",
                (saved.trigger_id, json.dumps(asdict(saved))),
            )
        return saved

    def set_enabled(self, trigger_id, enabled):
        trigger = next((t for t in self.list() if t.trigger_id == trigger_id), None)
        if not trigger:
            raise ProjectError("Choose a saved file trigger.")
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                "UPDATE file_triggers SET definition_json=? WHERE trigger_id=?",
                (json.dumps(asdict(replace(trigger, enabled=enabled))), trigger_id),
            )

    @staticmethod
    def signature(path):
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns

    def scan(self, now):
        """Caller owns the execution lease. Snapshot only stable, readable revisions."""
        now_text = utc_text(now)
        rejected = None
        for trigger in self.list():
            if not trigger.enabled:
                continue
            root = self.project.workspace / trigger.path
            if root.is_symlink() or _is_managed_workspace_path(self.project, root):
                continue
            try:
                paths = (
                    sorted(
                        p
                        for p in root.iterdir()
                        if not p.is_symlink() and p.is_file() and fnmatch.fnmatch(p.name, trigger.pattern)
                    )
                    if trigger.folder
                    else [root]
                )
            except OSError:
                continue
            for path in paths:
                if (
                    path.is_symlink()
                    or path.suffix.lower() != trigger.suffix
                    or path.name.startswith(("~$", "."))
                    or _is_managed_workspace_path(self.project, path)
                ):
                    continue
                try:
                    size, modified = self.signature(path)
                except OSError:
                    continue
                stored_path = stored_source_path(self.project.workspace, path.resolve())
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    observation = db.execute(
                        "SELECT size,modified,stable_since FROM trigger_observations WHERE trigger_id=? AND path=?",
                        (trigger.trigger_id, stored_path),
                    ).fetchone()
                    if not observation or tuple(observation[:2]) != (size, modified):
                        db.execute(
                            """INSERT INTO trigger_observations VALUES (?,?,?,?,?)
                            ON CONFLICT(trigger_id,path) DO UPDATE SET size=excluded.size,modified=excluded.modified,stable_since=excluded.stable_since""",
                            (trigger.trigger_id, stored_path, size, modified, now_text),
                        )
                        continue
                    if (
                        now - datetime.fromisoformat(observation["stable_since"])
                    ).total_seconds() < trigger.stable_seconds:
                        continue
                try:
                    digest = fingerprint(path)
                    if self.signature(path) != (size, modified):
                        continue
                except (OSError, ReaderError):
                    continue
                with _connect(self.project.database_path, mode="ro") as db:
                    if db.execute(
                        """SELECT 1 FROM trigger_events e JOIN file_triggers t USING(trigger_id)
                           WHERE e.path=? AND e.fingerprint=?
                           AND json_extract(t.definition_json,'$.version_id')=?
                           AND json_extract(t.definition_json,'$.source_id')=?""",
                        (stored_path, digest, trigger.version_id, trigger.source_id),
                    ).fetchone():
                        continue
                event_id = uuid4().hex
                folder = self.project.workspace / "trigger-inputs"
                if folder.is_symlink() or folder.resolve().parent != self.project.workspace.resolve():
                    raise ProjectError("Automation snapshot directory is outside the project.")
                folder.mkdir(exist_ok=True)
                snapshot = folder / f"in-{event_id[:20]}{trigger.suffix}"
                created = False
                try:
                    copy_digest = sha256()
                    with path.open("rb") as incoming, snapshot.open("xb") as outgoing:
                        created = True
                        while chunk := incoming.read(1024 * 1024):
                            outgoing.write(chunk)
                            copy_digest.update(chunk)
                    if (
                        copy_digest.hexdigest() != digest
                        or self.signature(path) != (size, modified)
                    ):
                        snapshot.unlink(missing_ok=True)
                        continue
                    options = ReadOptions(**trigger.options)
                except (OSError, ReaderError, ValueError):
                    if created:
                        snapshot.unlink(missing_ok=True)
                    continue
                try:
                    data = load_dataset(snapshot, options, expected_fingerprint=None)
                except (ReaderError, ValueError) as exc:
                    snapshot.unlink(missing_ok=True)
                    with _connect(self.project.database_path) as db:
                        self.sources._verify(db, write=True)
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(
                            "INSERT INTO trigger_events VALUES (?,?,?,?,?,'failed',?,1,?,?)",
                            (
                                event_id,
                                trigger.trigger_id,
                                stored_path,
                                digest,
                                "",
                                now_text,
                                now_text,
                                str(exc),
                            ),
                        )
                        db.execute(
                            "INSERT INTO trigger_attempts VALUES (?,?,1,?,'failed',NULL,?,?)",
                            (uuid4().hex, event_id, now_text, str(exc), now_text),
                        )
                    rejected = ("failed", None, str(exc), trigger.notify)
                    continue
                try:
                    with _connect(self.project.database_path) as db:
                        self.sources._verify(db, write=True)
                        db.execute("BEGIN IMMEDIATE")
                        source = self.sources._save(
                            db, snapshot.resolve(), options, digest, data.columns
                        )
                        db.execute(
                            "INSERT INTO trigger_events VALUES (?,?,?,?,?,'pending',?,0,?,NULL)",
                            (
                                event_id,
                                trigger.trigger_id,
                                stored_path,
                                digest,
                                source.source_id,
                                now_text,
                                now_text,
                            ),
                        )
                except Exception:
                    snapshot.unlink(missing_ok=True)
                    raise

        return rejected

    def claim(self, now):
        triggers = {t.trigger_id: t for t in self.list() if t.enabled}
        if not triggers:
            return None
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("BEGIN IMMEDIATE")
            triggers = {
                t.trigger_id: t
                for t in (
                    FileTrigger(**json.loads(r[0]))
                    for r in db.execute("SELECT definition_json FROM file_triggers")
                )
                if t.enabled
            }
            events = db.execute(
                "SELECT * FROM trigger_events WHERE status IN ('pending','retry') AND next_at<=? ORDER BY next_at,rowid",
                (utc_text(now),),
            ).fetchall()
            event = next((r for r in events if r["trigger_id"] in triggers), None)
            if not event:
                return None
            attempt, number = uuid4().hex, event["attempts"] + 1
            db.execute(
                "UPDATE trigger_events SET status='running',attempts=? WHERE event_id=?",
                (number, event["event_id"]),
            )
            db.execute(
                "INSERT INTO trigger_attempts VALUES (?,?,?,?, 'running',NULL,NULL,NULL)",
                (attempt, event["event_id"], number, utc_text(now)),
            )
            return triggers[event["trigger_id"]], dict(event), attempt, number

    def link(self, attempt, run_id):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                "UPDATE trigger_attempts SET run_id=? WHERE attempt_id=? AND status='running'",
                (run_id, attempt),
            )

    def finish(
        self, trigger, event, attempt, number, status, detail, now, *, retry=False, run_id=None
    ):
        retry = retry and status == "failed" and number <= trigger.retries
        next_at = (
            now + timedelta(seconds=min(3600, trigger.backoff_seconds * (2 ** (number - 1))))
            if retry
            else now
        )
        event_status = "retry" if retry else status
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                "UPDATE trigger_attempts SET status=?,detail=?,finished_at=?,run_id=COALESCE(?,run_id) WHERE attempt_id=? AND status='running'",
                (status, detail, utc_text(now), run_id, attempt),
            )
            db.execute(
                "UPDATE trigger_events SET status=?,next_at=?,detail=? WHERE event_id=? AND status='running'",
                (event_status, utc_text(next_at), detail, event["event_id"]),
            )
        return event_status

    def update_report_detail(self, attempt_id, event_id, detail):
        with execution_lease(self.project), _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not sqlite_table_exists(db, "trigger_events"):
                return
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE trigger_attempts SET detail=? WHERE attempt_id=?",
                (detail, attempt_id),
            )
            db.execute(
                "UPDATE trigger_events SET detail=? WHERE event_id=?",
                (detail, event_id),
            )

    def history(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "trigger_events"):
                return []
            return [
                dict(r)
                for r in db.execute("""SELECT e.*,a.number,a.status AS attempt_status,a.run_id,a.started_at,a.finished_at,a.detail AS attempt_detail
                FROM trigger_events e LEFT JOIN trigger_attempts a USING(event_id)
                ORDER BY e.created_at DESC,e.event_id,a.number DESC""")
            ]

    def recover_interrupted(self, runs, workflow_runs):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not sqlite_table_exists(db, "trigger_attempts"):
                return 0
            pending = db.execute("SELECT * FROM trigger_attempts WHERE status='running'").fetchall()
            for attempt in pending:
                run = runs.get(attempt["run_id"])
                workflow = workflow_runs.get(attempt["run_id"])
                status = run.status if run else workflow["status"] if workflow else "failed"
                if status not in ("completed", "failed", "cancelled"):
                    status = "failed"
                detail = (
                    "Recovered completed run."
                    if status == "completed"
                    else "Interrupted attempt. Inspect history before running again."
                )
                db.execute(
                    "UPDATE trigger_attempts SET status=?,detail=?,finished_at=? WHERE attempt_id=?",
                    (status, detail, utc_text(datetime.now(UTC)), attempt["attempt_id"]),
                )
                db.execute(
                    "UPDATE trigger_events SET status=?,detail=? WHERE event_id=?",
                    (status, detail, attempt["event_id"]),
                )
            return len(pending)
