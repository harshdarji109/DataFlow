"""Durable derived row links and export events; resolve chained origins."""

import json
from pathlib import Path

from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint, open_dataset
from dataflow.storage.db_utils import sqlite_table_exists
from dataflow.storage.metadata import _connect, _now
from dataflow.storage.sources import SourceStore, stored_source_path


def _descriptor(project, source):
    return {
        "source_id": source.source_id,
        "path": stored_source_path(project.workspace, source.path),
        "fingerprint": source.fingerprint,
        "options": source.options.to_dict(),
        "columns": source.columns,
    }


def record_join(db, project, output, result, left, right):
    db.execute("""CREATE TABLE IF NOT EXISTS join_lineage (
        source_id TEXT NOT NULL, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL,
        PRIMARY KEY(source_id,fingerprint))""")
    payload = {
        "inputs": [_descriptor(project, left), _descriptor(project, right)],
        "rows": [[int(v) if v else None for v in row.values[-2:]] for row in result.dataset.rows],
    }
    db.execute(
        "INSERT INTO join_lineage VALUES (?,?,?)",
        (output.source_id, output.fingerprint, json.dumps(payload)),
    )


def _exists(db, table):
    return sqlite_table_exists(db, table)


def _legacy_join(project, source, row):
    path = project.workspace / source["path"]
    if path.is_symlink() or path.resolve().parent != (project.workspace / "joins").resolve():
        return None
    manifest = path.with_suffix(".json")
    if manifest.is_symlink():
        return None
    try:
        if fingerprint(path) != source["fingerprint"]:
            return None
        data = json.loads(manifest.read_text(encoding="utf-8"))
        with open_dataset(path, ReadOptions(**source["options"])) as (columns, records):
            if tuple(columns) != tuple(source["columns"]):
                return None
            values = next((values for i, values in enumerate(records, 1) if i == row), None)
        if values is None:
            return None
        inputs = [
            {
                "source_id": data[f"{side}_source_id"],
                "path": data[side],
                "fingerprint": data[f"{side}_fingerprint"],
                "options": data[f"{side}_options"],
            }
            for side in ("left", "right")
        ]
        return inputs, [int(v) if v else None for v in values[-2:]]
    except (OSError, ValueError, KeyError, ReaderError):
        return None


def resolve_origins(project, source, row_number):
    from dataflow.engine.lineage import Origin

    origins = []
    with _connect(project.database_path, mode="ro") as db:
        SourceStore(project)._verify(db)
        has_join = _exists(db, "join_lineage")
        has_workflow = _exists(db, "workflow_origins")
        has_database = _exists(db, "database_extracts")
        has_trigger = _exists(db, "trigger_events")
        has_bulk = _exists(db, "import_batches")
        has_restore = _exists(db, "restored_sources")
        has_run_restore = _exists(db, "restored_run_sources")

        def visit(item, row, relation, seen):
            identity = (item.get("source_id"), item["fingerprint"], row)
            if identity in seen:
                return
            seen = seen | {identity}
            source_id, digest = identity[:2]
            if has_run_restore and source_id:
                recovered = db.execute(
                    "SELECT parent_json,rows_json FROM restored_run_sources WHERE source_id=? AND fingerprint=?",
                    (source_id, digest),
                ).fetchone()
                if recovered:
                    links = json.loads(recovered[1])
                    if 1 <= row <= len(links):
                        visit(json.loads(recovered[0]), links[row - 1], "Restored run input", seen)
                        return
            if has_restore and source_id:
                restored = db.execute(
                    """SELECT r.* FROM restored_sources s JOIN managed_revisions r USING(revision_id)
                    WHERE s.source_id=? AND s.fingerprint=?""",
                    (source_id, digest),
                ).fetchone()
                if restored:
                    visit(
                        {
                            "source_id": restored["source_id"],
                            "path": restored["original_path"],
                            "fingerprint": digest,
                            "options": json.loads(restored["options_json"]),
                            "columns": json.loads(restored["columns_json"]),
                        },
                        row,
                        "Restored revision",
                        seen,
                    )
                    return
            if has_workflow and source_id:
                found = db.execute(
                    "SELECT rows_json FROM workflow_origins WHERE source_id=? AND fingerprint=?",
                    (source_id, digest),
                ).fetchone()
                if found:
                    links = json.loads(found[0])
                    if 1 <= row <= len(links):
                        for parent, parent_row in links[row - 1]:
                            visit(parent, parent_row, "Workflow input", seen)
                        return
            if has_trigger and source_id:
                found = db.execute("SELECT path FROM trigger_events WHERE snapshot_id=? AND fingerprint=?", (source_id,digest)).fetchone()
                if found:
                    options = item.get("options", {})
                    origins.append(Origin(found[0], digest, options.get("sheet") or options.get("table") or "-", row, "Automation input"))
                    return
            if has_database and source_id:
                found = db.execute(
                    "SELECT connection_id,schema_name,table_name FROM database_extracts WHERE source_id=? AND fingerprint=? ORDER BY rowid DESC LIMIT 1",
                    (source_id, digest),
                ).fetchone()
                if found:
                    origins.append(Origin(f"Database connection {found[0][:8]}", digest,
                                          f"{found[1]}.{found[2]}", row, "Database snapshot"))
                    return
            if has_join and source_id:
                found = db.execute(
                    "SELECT payload_json FROM join_lineage WHERE source_id=? AND fingerprint=?",
                    (source_id, digest),
                ).fetchone()
                if found:
                    payload = json.loads(found[0])
                    if 1 <= row <= len(payload["rows"]):
                        for index, (parent, parent_row) in enumerate(
                            zip(payload["inputs"], payload["rows"][row - 1], strict=True)
                        ):
                            if parent_row:
                                visit(
                                    parent,
                                    parent_row,
                                    ("Left join input", "Right join input")[index],
                                    seen,
                                )
                        return
            if has_bulk and source_id:
                found = db.execute(
                    "SELECT manifest_json FROM import_batches WHERE source_id=? AND fingerprint=?",
                    (source_id, digest),
                ).fetchone()
                if found:
                    for entry in json.loads(found[0])["inputs"]:
                        offset = row - entry["first_row"]
                        if 0 <= offset < entry["row_count"]:
                            visit(
                                {**entry, "source_id": entry.get("input_source_id")},
                                offset + 1,
                                "Bulk input",
                                seen,
                            )
                            return
            legacy = _legacy_join(project, item, row) if "columns" in item else None
            if legacy:
                for index, (parent, parent_row) in enumerate(zip(*legacy, strict=True)):
                    if parent_row:
                        visit(
                            parent,
                            parent_row,
                            ("Legacy left join input", "Legacy right join input")[index],
                            seen,
                        )
                return
            options = item.get("options", {})
            origins.append(
                Origin(
                    str(item["path"]),
                    digest,
                    options.get("sheet") or options.get("table") or "—",
                    row,
                    relation,
                )
            )

        visit(source, row_number, "Original source", set())
    return origins


def record_export(store, run_id, kind, path):
    with store.connect(write=True) as db:
        db.execute(
            "INSERT INTO lineage_exports VALUES (?,?,?,?)",
            [run_id, kind, stored_source_path(store.project.workspace, Path(path).resolve()), _now()],
        )
