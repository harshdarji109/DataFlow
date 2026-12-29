"""Managed, fingerprint-verified source snapshots and explicit recovery."""

import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.shared import write_csv_rows
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import ProjectError, _connect, _now, ensure_project_migrations
from dataflow.storage.recovery import execution_lease
from dataflow.storage.schema_history import record_revision, revision_id
from dataflow.storage.sources import Source, SourceStore, stored_source_path


class _HashingWriter:
    def __init__(self, stream, digest):
        self._stream = stream
        self._digest = digest

    def write(self, data):
        self._digest.update(data)
        return self._stream.write(data)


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
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_managed_revisions_source_captured "
        "ON managed_revisions(source_id, captured_at)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS restored_sources (
        source_id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, fingerprint TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS restored_run_sources (
        source_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        parent_json TEXT NOT NULL, rows_json TEXT NOT NULL)""")
    ensure_project_migrations(db)


def _has(db, name):
    return sqlite_table_exists(db, name)


def _folder(project, name):
    folder = project.workspace / name
    if folder.is_symlink() or folder.resolve() != project.workspace.resolve() / name:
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
    if source.path.is_symlink():
        raise ProjectError("Source path cannot be a symbolic link.")
    if destination.is_symlink():
        raise ProjectError("Managed revision conflicts with a symbolic link.")
    if source.path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        from dataflow.engine.extra_readers import verify_sqlite_snapshot

        verify_sqlite_snapshot(source.path)
    if destination.exists():
        if fingerprint(destination) != source.fingerprint:
            raise ProjectError("Stored revision content is damaged.")
        if fingerprint(source.path) != source.fingerprint:
            raise ReaderError(
                "The registered source changed. Preview and save the current version first."
            )
        return False
    before_stat = source.path.stat()
    fd, temp_name = tempfile.mkstemp(
        prefix=".r-", suffix=destination.suffix, dir=destination.parent
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        digest = sha256()
        with source.path.open("rb") as incoming, temp.open("wb") as outgoing:
            shutil.copyfileobj(incoming, _HashingWriter(outgoing, digest), length=1024 * 1024)
        if digest.hexdigest() != source.fingerprint:
            raise ReaderError(
                "The registered source changed. Preview and save the current version first."
            )
        after_stat = source.path.stat()
        if (after_stat.st_size, after_stat.st_mtime_ns) != (
            before_stat.st_size,
            before_stat.st_mtime_ns,
        ) and fingerprint(source.path) != source.fingerprint:
            raise ReaderError("Source changed while capturing its revision.")
        if destination.is_symlink():
            raise ProjectError("Managed revision conflicts with a symbolic link.")
        if not destination.exists():
            try:
                if os.name == "nt":
                    os.rename(temp, destination)
                else:
                    os.link(temp, destination)
                return True
            except FileExistsError:
                pass
        if fingerprint(destination) != source.fingerprint:
            raise ProjectError("Stored revision content is damaged.")
        return False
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


def _resolve_target_path(db, project, source):
    folder = _folder(project, "revisions")
    path = _managed_name(folder, "", source.fingerprint, source.path.suffix.lower())
    if _has(db, "managed_revisions"):
        for (saved_path,) in db.execute(
            "SELECT DISTINCT managed_path FROM managed_revisions WHERE fingerprint=?",
            (source.fingerprint,),
        ):
            saved = project.workspace / saved_path
            if (
                not saved.is_symlink()
                and saved.suffix.lower() == source.path.suffix.lower()
                and saved.resolve().parent == folder.resolve()
                and saved.is_file()
            ):
                path = saved
                break
    return path


def capture_revision(db, project, source):
    _schema(db)
    if source.path.is_symlink():
        raise ProjectError("Source path cannot be a symbolic link.")
    identity = revision_id(source)
    existing = db.execute(
        "SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)
    ).fetchone()
    if existing:
        if fingerprint(source.path) != source.fingerprint:
            raise ReaderError(
                "The registered source changed. Preview and save the current version first."
            )
        revision = _decode(project, existing)
        if revision.source.path.is_symlink() or fingerprint(revision.source.path) != source.fingerprint:
            raise ProjectError("Stored revision content is damaged.")
        return revision
    path = _resolve_target_path(db, project, source)
    created_file = _copy_verified(source, path)
    try:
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
    except BaseException:
        if created_file:
            path.unlink(missing_ok=True)
        raise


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

    def list(self, source_id=None, *, db=None):
        def _query(conn):
            if not _has(conn, "managed_revisions"):
                return []
            rows = conn.execute(
                "SELECT * FROM managed_revisions"
                + (" WHERE source_id=?" if source_id else "")
                + " ORDER BY captured_at DESC, rowid DESC",
                (source_id,) if source_id else (),
            ).fetchall()
            return [_decode(self.project, row) for row in rows]

        if db is not None:
            return _query(db)
        with _connect(self.project.database_path, mode="ro") as conn:
            self.sources._verify(conn)
            return _query(conn)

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
        with execution_lease(self.project):
            with _connect(self.project.database_path, mode="ro") as db:
                self.sources._verify(db, write=True)
                row = (
                    db.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
                    if _has(db, "sources")
                    else None
                )
                if not row:
                    raise ProjectError("Select an available registered source.")
                source = self.sources._decode(row)
                identity = revision_id(source)
                existing = (
                    db.execute(
                        "SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)
                    ).fetchone()
                    if _has(db, "managed_revisions")
                    else None
                )
                target_path = None if existing else _resolve_target_path(db, self.project, source)

            created_file = False
            if existing:
                if fingerprint(source.path) != source.fingerprint:
                    raise ReaderError(
                        "The registered source changed. Preview and save the current version first."
                    )
                revision = _decode(self.project, existing)
                if (
                    revision.source.path.is_symlink()
                    or fingerprint(revision.source.path) != source.fingerprint
                ):
                    raise ProjectError("Stored revision content is damaged.")
            else:
                created_file = _copy_verified(source, target_path)

            try:
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    db.execute("BEGIN IMMEDIATE")
                    _schema(db)
                    current_row = db.execute(
                        "SELECT * FROM sources WHERE source_id=?", (source_id,)
                    ).fetchone()
                    if not current_row:
                        raise ProjectError("Select an available registered source.")
                    current = self.sources._decode(current_row)
                    if current != source:
                        raise ReaderError(
                            "The registered source changed. Preview and save the current version first."
                        )
                    existing_row = db.execute(
                        "SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)
                    ).fetchone()
                    if existing_row:
                        revision = _decode(self.project, existing_row)
                    else:
                        record_revision(db, source)
                        db.execute(
                            "INSERT INTO managed_revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (
                                identity,
                                source.source_id,
                                source.fingerprint,
                                stored_source_path(self.project.workspace, source.path),
                                stored_source_path(self.project.workspace, target_path),
                                json.dumps(source.options.to_dict()),
                                json.dumps(source.columns),
                                json.dumps(source.overrides),
                                _now(),
                                target_path.stat().st_size,
                            ),
                        )
                        revision = _decode(
                            self.project,
                            db.execute(
                                "SELECT * FROM managed_revisions WHERE revision_id=?", (identity,)
                            ).fetchone(),
                        )
                    if enable:
                        db.execute(
                            "INSERT INTO revision_settings VALUES (?,1) ON CONFLICT(source_id) DO UPDATE SET enabled=1",
                            (source_id,),
                        )
                    return revision
            except BaseException:
                if created_file and target_path is not None:
                    target_path.unlink(missing_ok=True)
                raise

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
        if original.path.is_symlink():
            raise ProjectError("Managed revision cannot be a symbolic link.")
        folder = _folder(self.project, "restored")
        destination = _managed_name(folder, "restore-", uuid4().hex[:16], original.path.suffix)
        if destination.is_symlink():
            raise ProjectError("Restored destination cannot be a symbolic link.")
        with execution_lease(self.project):
            created = False
            try:
                created = _copy_verified(original, destination)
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
        if destination.is_symlink():
            raise ProjectError("Restored destination cannot be a symbolic link.")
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

                    def _iter_records():
                        while batch := rows.fetchmany(1024):
                            for record in batch:
                                origins.append(record[0])
                                yield record[1:]

                    with destination.open("x", encoding="utf-8-sig", newline="") as stream:
                        created = True
                        safe_columns, _ = write_csv_rows(stream, run.columns, _iter_records())
                with _connect(self.project.database_path) as db:
                    self.sources._verify(db, write=True)
                    db.execute("BEGIN IMMEDIATE")
                    source = self.sources._save(
                        db,
                        destination.resolve(),
                        ReadOptions(),
                        fingerprint(destination),
                        safe_columns,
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

    def _protected_from_db(self, db):
        from dataflow.storage.analytics import AnalyticsStore

        protected = set()
        if _has(db, "sources"):
            protected.update(
                row[0]
                for row in db.execute(
                    "SELECT fingerprint FROM sources WHERE project_id=?",
                    (self.project.project_id,),
                )
            )
        if _has(db, "pipeline_versions"):
            columns = {r[1] for r in db.execute("PRAGMA table_info(pipeline_versions)")}
            if "source_revision_json" in columns:
                for (payload,) in db.execute(
                    "SELECT source_revision_json FROM pipeline_versions WHERE source_revision_json IS NOT NULL"
                ):
                    protected.add(json.loads(payload)["fingerprint"])
        if _has(db, "workflow_versions"):
            for (nodes_json,) in db.execute("SELECT nodes_json FROM workflow_versions"):
                for node in json.loads(nodes_json):
                    if node.get("kind") == "source" and (node.get("params") or {}).get("revision"):
                        protected.add(node["params"]["revision"]["fingerprint"])

        analytics = AnalyticsStore(self.project)
        if analytics.path.exists():
            with analytics.connect() as adb:
                protected.update(
                    json.loads(row[0])["fingerprint"]
                    for row in adb.execute("SELECT source_json FROM runs").fetchall()
                )

        restored = set()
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
                protected.update(
                    parent["fingerprint"] for links in json.loads(payload) for parent, _ in links
                )
        if _has(db, "join_lineage"):
            for (payload,) in db.execute("SELECT payload_json FROM join_lineage"):
                protected.update(
                    entry["fingerprint"] for entry in json.loads(payload)["inputs"]
                )

        joins_dir = self.project.workspace / "joins"
        if joins_dir.is_dir() and not joins_dir.is_symlink():
            for manifest in joins_dir.glob("join-*.json"):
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

    def _protected(self, db=None):
        if db is not None:
            return self._protected_from_db(db)
        with _connect(self.project.database_path, mode="ro") as conn:
            self.sources._verify(conn)
            return self._protected_from_db(conn)

    def _prune_candidates(self, db, source_id, keep=5):
        if keep < 1:
            raise ProjectError("Keep at least one managed revision.")
        protected, restored = self._protected_from_db(db)
        return [
            r
            for r in self.list(source_id, db=db)[keep:]
            if r.source.fingerprint not in protected and r.revision_id not in restored
        ]

    def prune_candidates(self, source_id, keep=5):
        """Only older revisions with no known use are eligible for explicit removal."""
        if keep < 1:
            raise ProjectError("Keep at least one managed revision.")
        with _connect(self.project.database_path, mode="ro") as db:
            self.sources._verify(db)
            return self._prune_candidates(db, source_id, keep)

    def prune(self, source_id, keep, expected_ids):
        with execution_lease(self.project):
            staged = []
            freed = 0
            with _connect(self.project.database_path) as db:
                self.sources._verify(db, write=True)
                db.execute("BEGIN IMMEDIATE")
                candidates = self._prune_candidates(db, source_id, keep)
                if {r.revision_id for r in candidates} != set(expected_ids):
                    raise ProjectError("Retention eligibility changed. Review the selection again.")
                candidate_ids = {r.revision_id for r in candidates}
                remaining_paths = (
                    {
                        (self.project.workspace / row[0]).resolve()
                        for row in db.execute(
                            "SELECT managed_path, revision_id FROM managed_revisions"
                        ).fetchall()
                        if row[1] not in candidate_ids
                    }
                    if _has(db, "managed_revisions")
                    else set()
                )
                protected, _ = self._protected_from_db(db)
                revisions_dir = (self.project.workspace / "revisions").resolve()
                try:
                    seen_paths = set()
                    for revision in candidates:
                        path = revision.source.path
                        if (
                            path.is_symlink()
                            or path.resolve() in remaining_paths
                            or path.resolve() in seen_paths
                            or revision.source.fingerprint in protected
                            or path.resolve().parent != revisions_dir
                        ):
                            continue
                        if path.exists():
                            seen_paths.add(path.resolve())
                            stage = path.with_name(f".prune-{uuid4().hex}")
                            size = path.stat().st_size
                            os.replace(path, stage)
                            staged.append((path, stage, size))
                    for r in candidates:
                        db.execute(
                            "DELETE FROM managed_revisions WHERE revision_id=?",
                            (r.revision_id,),
                        )
                except BaseException:
                    for orig, stage, _ in reversed(staged):
                        if stage.exists() and not orig.exists():
                            os.replace(stage, orig)
                    raise
            for _, stage, size in staged:
                stage.unlink(missing_ok=True)
                freed += size
            return len(candidates), freed
