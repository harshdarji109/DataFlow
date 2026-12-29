"""Persistent local schedule definitions and claimed execution occurrences."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, ensure_project_migrations
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import execution_lease
from dataflow.storage.sources import SourceStore


def utc_text(value):
    if value.tzinfo is None:
        raise ValueError("Schedule time must include a timezone.")
    return value.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Schedule:
    schedule_id: str
    version_id: str
    next_at: str
    interval_minutes: int
    enabled: bool


class ScheduleStore:
    def __init__(self, project, *, workflow=False):
        self.project = project
        self.workflow = workflow
        self.table = "workflow_schedules" if workflow else "schedules"
        self.occurrences = "workflow_schedule_occurrences" if workflow else "schedule_occurrences"
        self.target_table = "workflow_versions" if workflow else "pipeline_versions"
        self.sources = SourceStore(project)

    def _schema(self, db):
        db.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (schedule_id TEXT PRIMARY KEY,
            version_id TEXT NOT NULL REFERENCES {self.target_table}(version_id), next_at TEXT NOT NULL,
            interval_minutes INTEGER NOT NULL, enabled INTEGER NOT NULL)""")
        db.execute(f"""CREATE TABLE IF NOT EXISTS {self.occurrences} (occurrence_id TEXT PRIMARY KEY,
            schedule_id TEXT NOT NULL REFERENCES {self.table}(schedule_id), due_at TEXT NOT NULL,
            started_at TEXT NOT NULL, status TEXT NOT NULL, run_id TEXT, detail TEXT,
            UNIQUE(schedule_id,due_at))""")
        ensure_project_migrations(db)

    def _exists(self, db):
        return sqlite_table_exists(db, self.table)

    def list(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not self._exists(db):
                return []
            return [
                Schedule(r[0], r[1], r[2], r[3], bool(r[4]))
                for r in db.execute(f"SELECT * FROM {self.table} ORDER BY next_at, schedule_id")
            ]

    def save(self, version_id, start, interval_minutes=0, *, report_format=""):
        from dataflow.storage.workflows import WorkflowStore

        versions = WorkflowStore(self.project) if self.workflow else PipelineStore(self.project)
        if not any(v.version_id == version_id for v in versions.list_versions()):
            raise ProjectError("Select a saved pipeline version.")
        if not isinstance(interval_minutes, int) or not 0 <= interval_minutes <= 525600:
            raise ValueError("Interval must be 0 (once) or 1–525600 minutes.")
        if report_format not in ("", "html", "pdf"):
            raise ValueError("Choose HTML or PDF for scheduled reports.")
        schedule = Schedule(uuid4().hex, version_id, utc_text(start), interval_minutes, True)
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            self._schema(db)
            db.execute(
                f"INSERT INTO {self.table} VALUES (?,?,?,?,?)",
                (
                    schedule.schedule_id,
                    schedule.version_id,
                    schedule.next_at,
                    schedule.interval_minutes,
                    1,
                ),
            )
            if report_format:
                db.execute("CREATE TABLE IF NOT EXISTS scheduled_report_options (schedule_id TEXT PRIMARY KEY, format TEXT NOT NULL)")
                db.execute("INSERT INTO scheduled_report_options VALUES (?,?)", (schedule.schedule_id, report_format))
        return schedule

    def report_format(self, occurrence):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not sqlite_table_exists(db, "scheduled_report_options"):
                return ""
            row = db.execute(f"SELECT r.format FROM scheduled_report_options r JOIN {self.occurrences} o USING(schedule_id) WHERE o.occurrence_id=?", (occurrence,)).fetchone()
            return row[0] if row else ""

    def set_enabled(self, schedule_id, enabled):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not self._exists(db):
                raise ProjectError("Schedule not found.")
            if enabled:
                row = db.execute(
                    f"SELECT interval_minutes,next_at FROM {self.table} WHERE schedule_id=?",
                    (schedule_id,),
                ).fetchone()
                if row is None:
                    raise ProjectError("Schedule not found.")
                if (
                    row[0] == 0
                    and db.execute(
                        f"SELECT 1 FROM {self.occurrences} WHERE schedule_id=?", (schedule_id,)
                    ).fetchone()
                ):
                    raise ProjectError(
                        "This one-time schedule has already fired. Create a new schedule."
                    )
            db.execute(
                f"UPDATE {self.table} SET enabled=? WHERE schedule_id=?",
                (int(enabled), schedule_id),
            )

    def claim_due(self, now):
        """Atomically claim at most one schedule; coalesce missed intervals into one run."""
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not self._exists(db):
                return None
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                f"SELECT * FROM {self.table} WHERE enabled=1 AND next_at<=? ORDER BY next_at,schedule_id LIMIT 1",
                (utc_text(now),),
            ).fetchone()
            if row is None:
                return None
            sid, version, due, interval, _ = row
            occurrence = uuid4().hex
            if interval:
                start = datetime.fromisoformat(due)
                delta = timedelta(minutes=interval)
                next_at = start + (int((now - start) // delta) + 1) * delta
                db.execute(
                    f"UPDATE {self.table} SET next_at=? WHERE schedule_id=?",
                    (utc_text(next_at), sid),
                )
            else:
                db.execute(f"UPDATE {self.table} SET enabled=0 WHERE schedule_id=?", (sid,))
            db.execute(
                f"INSERT INTO {self.occurrences} VALUES (?,?,?,?,?,?,?)",
                (occurrence, sid, due, utc_text(now), "running", None, None),
            )
            return occurrence, version

    def finish(self, occurrence, status, run_id=None, detail=None):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                f"UPDATE {self.occurrences} SET status=?,run_id=COALESCE(?,run_id),detail=? WHERE occurrence_id=? AND status='running'",
                (status, run_id, detail, occurrence),
            )

    def link_run(self, occurrence, run_id):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute(
                f"UPDATE {self.occurrences} SET run_id=? WHERE occurrence_id=? AND status='running'",
                (run_id, occurrence),
            )

    def update_report_detail(self, occurrence_id, detail):
        with execution_lease(self.project), _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not self._exists(db):
                return
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                f"UPDATE {self.occurrences} SET detail=? WHERE occurrence_id=?",
                (detail, occurrence_id),
            )

    def recover_interrupted(self, runs):
        with _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            if not self._exists(db):
                return 0
            rows = db.execute(
                f"SELECT occurrence_id,run_id FROM {self.occurrences} WHERE status='running'"
            ).fetchall()
            for occurrence, run_id in rows:
                run = runs.get(run_id)
                if self.workflow:
                    status = (
                        run["status"]
                        if run and run["status"] in ("completed", "failed", "cancelled")
                        else "failed"
                    )
                    detail = (
                        run["error"]
                        if run
                        else "Interrupted before a run was recorded; no automatic retry."
                    )
                    db.execute(
                        f"UPDATE {self.occurrences} SET status=?,detail=? WHERE occurrence_id=?",
                        (status, detail, occurrence),
                    )
                    continue
                status = (
                    run.status
                    if run and run.status in ("completed", "failed", "cancelled")
                    else "failed"
                )
                detail = (
                    run.error
                    if run
                    else "Interrupted before a run was recorded; no automatic retry."
                )
                db.execute(
                    f"UPDATE {self.occurrences} SET status=?,detail=? WHERE occurrence_id=?",
                    (status, detail, occurrence),
                )
            return len(rows)

    def history(self):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not self._exists(db):
                return []
            return [
                tuple(r)
                for r in db.execute(
                    f"SELECT started_at,status,run_id,detail,schedule_id,due_at FROM {self.occurrences} ORDER BY started_at DESC, occurrence_id DESC"
                )
            ]
