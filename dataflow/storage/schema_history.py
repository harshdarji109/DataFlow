"""Metadata-only source revision and schema observations."""

import hashlib
import json

from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import _connect, _now, ensure_project_migrations


def revision_id(source):
    identity = (
        source.source_id,
        source.fingerprint,
        source.options.to_dict(),
        source.columns,
        source.overrides,
    )
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def record_revision(db, source, inferred=None):
    db.execute("""CREATE TABLE IF NOT EXISTS schema_revisions (
        revision_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        options_json TEXT NOT NULL, columns_json TEXT NOT NULL, expected_json TEXT NOT NULL,
        inferred_json TEXT, captured_at TEXT NOT NULL)""")
    ensure_project_migrations(db)
    db.execute(
        """INSERT INTO schema_revisions VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(revision_id) DO UPDATE SET expected_json=excluded.expected_json,
        inferred_json=COALESCE(excluded.inferred_json,schema_revisions.inferred_json)""",
        (
            revision_id(source),
            source.source_id,
            source.fingerprint,
            json.dumps(source.options.to_dict()),
            json.dumps(source.columns),
            json.dumps(source.overrides),
            json.dumps(inferred) if inferred is not None else None,
            _now(),
        ),
    )


def capture_profile(project, source, report):
    from dataflow.storage.sources import SourceStore

    with _connect(project.database_path) as db:
        SourceStore(project)._verify(db, write=True)
        record_revision(db, source, {c.name: c.suggested_type for c in report.columns})


def inferred_schema(project, source):
    with _connect(project.database_path, mode="ro") as db:
        if not sqlite_table_exists(db, "schema_revisions"):
            return {}
        row = db.execute(
            "SELECT inferred_json FROM schema_revisions WHERE revision_id=?", (revision_id(source),)
        ).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def record_check(project, source, candidate, changes):
    from dataflow.storage.sources import SourceStore

    with _connect(project.database_path) as db:
        SourceStore(project)._verify(db, write=True)
        record_revision(db, source)
        db.execute("""CREATE TABLE IF NOT EXISTS schema_checks (
            check_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, baseline_id TEXT NOT NULL,
            candidate_fingerprint TEXT NOT NULL, changes_json TEXT NOT NULL, checked_at TEXT NOT NULL)""")
        payload = json.dumps(changes, sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(
            (revision_id(source) + revision_id(candidate) + payload).encode()
        ).hexdigest()
        db.execute(
            "INSERT OR IGNORE INTO schema_checks VALUES (?,?,?,?,?,?)",
            (
                key,
                source.source_id,
                revision_id(source),
                candidate.fingerprint,
                payload,
                _now(),
            ),
        )
