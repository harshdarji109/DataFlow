"""Managed, fingerprint-verified source snapshots and explicit recovery."""

import csv
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.storage.metadata import ProjectError, _connect, _now
from dataflow.storage.recovery import execution_lease
from dataflow.storage.schema_history import record_revision, revision_id
from dataflow.storage.sources import Source, SourceStore, stored_source_path


@dataclass(frozen=True)
class ManagedRevision:
    revision_id: str
    source: Source
    original_path: str
    captured_at: str
    size: int


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS revision_settings (
        source_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS managed_revisions (
        revision_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        original_path TEXT NOT NULL, managed_path TEXT NOT NULL, options_json TEXT NOT NULL,
        columns_json TEXT NOT NULL, overrides_json TEXT NOT NULL, captured_at TEXT NOT NULL,
        size_bytes INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS restored_sources (
        source_id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, fingerprint TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS restored_run_sources (
        source_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        parent_json TEXT NOT NULL, rows_json TEXT NOT NULL)""")


def _has(db, name):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    )


def _folder(project, name):
    folder = project.workspace / name
    if folder.resolve() != project.workspace.resolve() / name:
        raise ProjectError("Managed data directory is outside the workspace.")
    folder.mkdir(exist_ok=True)
    return folder


def _managed_name(folder, prefix, token, suffix):
    if sys.platform == "win32":
        available = 259 - len(str(folder / (prefix + suffix)).encode("utf-16-le")) // 2
        if available < 12:
            raise ProjectError(
                "Workspace path is too long for managed revisions. Move it to a shorter folder."
            )
        token = token[:available]
    return folder / (prefix + token + suffix)


def _copy_verified(source, destination):
    if fingerprint(source.path) != source.fingerprint:
        raise ReaderError(
            "The registered source changed. Preview and save the current version first."
        )
    fd, temp_name = tempfile.mkstemp(
        prefix=".r-", suffix=destination.suffix, dir=destination.parent
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        shutil.copyfile(source.path, temp)
        if (
            fingerprint(temp) != source.fingerprint
            or fingerprint(source.path) != source.fingerprint
        ):
            raise ReaderError("Source changed while capturing its revision.")
        if destination.is_symlink():
            raise ProjectError("Managed revision conflicts with a symbolic link.")
        if not destination.exists():
            if os.name == "nt":
                os.rename(temp, destination)
            else:
                os.link(temp, destination)
        elif fingerprint(destination) != source.fingerprint:
            raise ProjectError("Stored revision content is damaged.")
    finally:
        temp.unlink(missing_ok=True)


def _decode(project, row):
    source = Source(
        row["source_id"],
        project.workspace / row["managed_path"],
        ReadOptions(**json.loads(row["options_json"])),
        row["fingerprint"],
        tuple(json.loads(row["columns_json"])),
        json.loads(row["overrides_json"]),
    )
    return ManagedRevision(
        row["revision_id"], source, row["original_path"], row["captured_at"], row["size_bytes"]
    )


def capture_revision(db, project, source):
    _schema(db)
    if fingerprint(source.path) != source.fingerprint:
        raise ReaderError(
            "The registered source changed. Preview and save the current version first."
        )
    identity = revision_id(source)
    existing = db.execute(
        "SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)
    ).fetchone()
    if existing:
        revision = _decode(project, existing)
        if fingerprint(revision.source.path) != source.fingerprint:
            raise ProjectError("Stored revision content is damaged.")
        return revision
    folder = _folder(project, "revisions")
    path = _managed_name(folder, "", source.fingerprint, source.path.suffix.lower())
    for (saved_path,) in db.execute(
        "SELECT DISTINCT managed_path FROM managed_revisions WHERE fingerprint=?",
        (source.fingerprint,),
    ):
        saved = project.workspace / saved_path
        if (
            saved.suffix.lower() == source.path.suffix.lower()
            and saved.resolve().parent == folder.resolve()
            and saved.is_file()
        ):
            path = saved
            break
    _copy_verified(source, path)
    record_revision(db, source)
    db.execute(
        "INSERT INTO managed_revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            identity,
            source.source_id,
            source.fingerprint,
            stored_source_path(project.workspace, source.path),
            stored_source_path(project.workspace, path),
            json.dumps(source.options.to_dict()),
            json.dumps(source.columns),
            json.dumps(source.overrides),
            _now(),
            path.stat().st_size,
        ),
    )
    return _decode(
        project,
        db.execute("SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)).fetchone(),
    )


def capture_if_enabled(db, project, source):
    if (
        _has(db, "revision_settings")
        and db.execute(
            "SELECT 1 FROM revision_settings WHERE source_id=? AND enabled=1", (source.source_id,)
        ).fetchone()
    ):
        capture_revision(db, project, source)


class RevisionStore:
    def __init__(self, project):
        self.project = project
        self.sources = SourceStore(project)

    def list(self, source_id=None):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            if not _has(db, "managed_revisions"):
                return []
            rows = db.execute(
                "SELECT * FROM managed_revisions"
                + (" WHERE source_id=?" if source_id else "")
                + " ORDER BY captured_at DESC, rowid DESC",
                (source_id,) if source_id else (),
            ).fetchall()
        return [_decode(self.project, row) for row in rows]

    def enabled(self, source_id):
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            return bool(
                _has(db, "revision_settings")
                and db.execute(
                    "SELECT 1 FROM revision_settings WHERE source_id=? AND enabled=1", (source_id,)
                ).fetchone()
            )

    def capture(self, source_id, *, enable=False):
        with execution_lease(self.project), _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
            if not row:
                raise ProjectError("Select an available registered source.")
            revision = capture_revision(db, self.project, self.sources._decode(row))
            if enable:
                db.execute(
                    "INSERT INTO revision_settings VALUES (?,1) ON CONFLICT(source_id) DO UPDATE SET enabled=1",
                    (source_id,),
                )
            return revision

    def disable(self, source_id):
        with execution_lease(self.project), _connect(self.project.database_path) as db:
            self.sources._verify(db, write=True)
            _schema(db)
            db.execute("UPDATE revision_settings SET enabled=0 WHERE source_id=?", (source_id,))

    def get(self, identity):
        revision = next((r for r in self.list() if r.revision_id == identity), None)
        if not revision:
            raise ProjectError("The managed revision is unavailable.")
        return revision

    def restore(self, identity):
        revision = self.get(identity)
        original = revision.source
        folder = _folder(self.project, "restored")
        destination = _managed_name(folder, "restore-", uuid4().hex[:16], original.path.suffix)
        with execution_lease(self.project):
            created = False
            try:
                _copy_verified(original, destination)
                created = True
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    db.execute("BEGIN IMMEDIATE")
                    source = self.sources._save(
                        db,
                        destination.resolve(),
                        original.options,
                        original.fingerprint,
                        original.columns,
                    )
                    db.execute(
                        "UPDATE sources SET overrides_json=? WHERE source_id=?",
                        (json.dumps(original.overrides), source.source_id),
                    )
                    source = replace(source, overrides=original.overrides)
                    record_revision(db, source)
                    _schema(db)
                    db.execute(
                        "INSERT INTO restored_sources VALUES (?,?,?)",
                        (source.source_id, identity, source.fingerprint),
                    )
                return source
            except BaseException:
                if created:
                    destination.unlink(missing_ok=True)
                raise

    def storage_bytes(self):
        return sum({r.source.path: r.size for r in self.list()}.values())

    def restore_run(self, run_id):
        from dataflow.storage.analytics import AnalyticsStore, _table

        analytics = AnalyticsStore(self.project)
        run = analytics.get(run_id)
        if run.status != "completed":
            raise ProjectError("Select a completed run to restore.")
        folder = _folder(self.project, "restored")
        destination = _managed_name(folder, "restore-run-", uuid4().hex[:16], ".csv")
        with execution_lease(self.project):
            created = False
            try:
                with analytics.connect() as db:
                    parent = db.execute(
                        "SELECT source_json FROM runs WHERE run_id=?", [run_id]
                    ).fetchone()[0]
                    rows = db.execute(
                        "SELECT source_row,"
                        + ",".join(f"c{i}" for i in range(len(run.columns)))
                        + f" FROM {_table(run_id)} ORDER BY source_row"
                    )
                    origins = []
                    with destination.open("x", encoding="utf-8-sig", newline="") as stream:
                        created = True
                        writer = csv.writer(stream)
                        writer.writerow(run.columns)
                        while batch := rows.fetchmany(1024):
                            for record in batch:
                                origins.append(record[0])
                                writer.writerow(record[1:])
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    db.execute("BEGIN IMMEDIATE")
                    source = self.sources._save(
                        db,
                        destination.resolve(),
                        ReadOptions(),
                        fingerprint(destination),
                        run.columns,
                    )
                    _schema(db)
                    db.execute(
                        "INSERT INTO restored_run_sources VALUES (?,?,?,?,?)",
                        (source.source_id, run_id, source.fingerprint, parent, json.dumps(origins)),
                    )
                return source
            except BaseException:
                if created:
                    destination.unlink(missing_ok=True)
                raise

    def _protected(self):
        from dataflow.storage.analytics import AnalyticsStore
        from dataflow.storage.pipelines import PipelineStore

        protected = {s.fingerprint for s in self.sources.list_sources()}
        protected.update(
            v.source_revision.fingerprint
            for v in PipelineStore(self.project).list_versions()
            if v.source_revision
        )
        from dataflow.storage.workflows import WorkflowStore
        protected.update(n.params["revision"]["fingerprint"] for v in WorkflowStore(self.project).list_versions() for n in v.nodes if n.kind == "source" and n.params.get("revision"))
        analytics = AnalyticsStore(self.project)
        if analytics.path.exists():
            with analytics.connect() as db:
                protected.update(
                    json.loads(row[0])["fingerprint"]
                    for row in db.execute("SELECT source_json FROM runs").fetchall()
                )
        restored = set()
        with _connect(self.project.database_path, mode="ro") as db:
            if _has(db, "restored_sources"):
                restored.update(
                    row[0] for row in db.execute("SELECT revision_id FROM restored_sources")
                )
            if _has(db, "import_batches"):
                for (payload,) in db.execute("SELECT manifest_json FROM import_batches"):
                    protected.update(
                        entry["fingerprint"] for entry in json.loads(payload)["inputs"]
                    )
            if _has(db, "workflow_origins"):
                for (payload,) in db.execute("SELECT rows_json FROM workflow_origins"):
                    protected.update(parent["fingerprint"] for links in json.loads(payload) for parent, _ in links)
            if _has(db, "join_lineage"):
                for (payload,) in db.execute("SELECT payload_json FROM join_lineage"):
                    protected.update(
                        entry["fingerprint"] for entry in json.loads(payload)["inputs"]
                    )
        for manifest in (self.project.workspace / "joins").glob("join-*.json"):
            if manifest.is_symlink():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                protected.update(
                    data[k] for k in ("left_fingerprint", "right_fingerprint") if k in data
                )
            except (OSError, ValueError):
                continue
        return protected, restored

    def prune_candidates(self, source_id, keep=5):
        """Only older revisions with no known use are eligible for explicit removal."""
        if keep < 1:
            raise ProjectError("Keep at least one managed revision.")
        protected, restored = self._protected()
        return [
            r
            for r in self.list(source_id)[keep:]
            if r.source.fingerprint not in protected and r.revision_id not in restored
        ]

    def prune(self, source_id, keep, expected_ids):
        with execution_lease(self.project):
            with _connect(self.project.database_path) as db:
                self.sources._verify(db, write=True)
                db.execute("BEGIN IMMEDIATE")
                candidates = self.prune_candidates(source_id, keep)
                if {r.revision_id for r in candidates} != set(expected_ids):
                    raise ProjectError("Retention eligibility changed. Review the selection again.")
                for r in candidates:
                    db.execute(
                        "DELETE FROM managed_revisions WHERE revision_id=?", (r.revision_id,)
                    )
            freed = 0
            with _connect(self.project.database_path) as db:
                db.execute("BEGIN IMMEDIATE")
                remaining = {
                    self.project.workspace / row[0]
                    for row in db.execute("SELECT managed_path FROM managed_revisions")
                }
                protected, _ = self._protected()
                for revision in candidates:
                    path = revision.source.path
                    if (
                        path in remaining
                        or revision.source.fingerprint in protected
                        or path.resolve().parent != self.project.workspace.resolve() / "revisions"
                        or path.is_symlink()
                    ):
                        continue
                    if path.exists():
                        size = path.stat().st_size
                        path.unlink()
                        freed += size
            return len(candidates), freed
