"""Combine verified CSV/XLSX records into a reusable source with row origins."""

import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint, open_dataset
from dataflow.shared import csv_safe, write_csv_rows
from dataflow.storage.metadata import ProjectError, _connect, _now
from dataflow.storage.recovery import execution_lease
from dataflow.storage.sources import SourceStore, stored_source_path


class _HashingRawWriter(io.RawIOBase):
    def __init__(self, stream):
        self._stream = stream
        self._hash = hashlib.sha256()

    def writable(self):
        return True

    def write(self, data):
        chunk = bytes(data)
        self._hash.update(chunk)
        return self._stream.write(chunk)

    def flush(self):
        self._stream.flush()

    def hexdigest(self):
        return self._hash.hexdigest()


class BulkCancelled(RuntimeError):
    pass


def _check(cancel):
    if cancel and cancel():
        raise BulkCancelled("Bulk import cancelled.")


@dataclass(frozen=True)
class BulkFile:
    path: Path
    options: ReadOptions
    digest: str
    columns: tuple[str, ...]
    count: int
    sample: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class BulkPlan:
    files: tuple[BulkFile, ...]
    targets: tuple[tuple[str, ...], ...]
    columns: tuple[str, ...]
    count: int
    sample: tuple[tuple[str, ...], ...]


def inspect_bulk(inputs, *, cancel=None, progress=None):
    files, seen, errors = [], set(), []
    for index, (path, options) in enumerate(inputs):
        _check(cancel)
        path = Path(path).resolve()
        try:
            if path.suffix.lower() not in (".csv", ".xlsx"):
                raise ReaderError("Choose CSV or XLSX files.")
            if (path, options) in seen:
                raise ReaderError("The same file and import settings were selected twice.")
            seen.add((path, options))
            digest = fingerprint(path)
            sample, count = [], 0
            with open_dataset(path, options) as (columns, rows):
                for count, row in enumerate(rows, 1):
                    if count % 256 == 0:
                        _check(cancel)
                    if count <= 100:
                        sample.append(row)
            if fingerprint(path) != digest:
                raise ReaderError("File changed during inspection. Inspect again.")
        except (OSError, ReaderError) as exc:
            errors.append(f"{path.name}: {exc}")
            if progress:
                progress(index, f"Error: {exc}")
            continue
        files.append(BulkFile(path, options, digest, columns, count, tuple(sample)))
        if progress:
            progress(index, str(count))
    if errors:
        raise ReaderError("\n".join(errors))
    if not files:
        raise ReaderError("Choose at least one file.")
    return tuple(files)


def _mapped(row, targets, columns):
    values = dict(zip(targets, row, strict=True))
    return tuple(values.get(column, "") for column in columns)


def plan_bulk(files, mappings=None):
    if not files:
        raise ReaderError("Inspect files before mapping columns.")
    mappings = [{} for _ in files] if mappings is None else mappings
    if len(mappings) != len(files):
        raise ReaderError("Provide one mapping per input.")
    targets, columns = [], []
    for file, mapping in zip(files, mappings, strict=True):
        if not isinstance(mapping, dict) or any(
            not isinstance(value, str) for value in mapping.values()
        ):
            raise ReaderError(f"{file.path.name}: mappings must use text column names.")
        if set(mapping) - set(file.columns):
            raise ReaderError(f"{file.path.name}: mapping refers to an unknown column.")
        target = tuple(mapping.get(column, column).strip() for column in file.columns)
        if any(not name for name in target) or len(set(target)) != len(target):
            raise ReaderError(f"{file.path.name}: output column names must be nonempty and unique.")
        targets.append(target)
        columns.extend(name for name in target if name not in columns)
    sample = []
    for file, target in zip(files, targets, strict=True):
        sample.extend(_mapped(row, target, columns) for row in file.sample[: 100 - len(sample)])
        if len(sample) == 100:
            break
    return BulkPlan(
        tuple(files), tuple(targets), tuple(columns), sum(f.count for f in files), tuple(sample)
    )


def _manifest(project, plan, name):
    inputs, start = [], 1
    for file, target in zip(plan.files, plan.targets, strict=True):
        identity = {
            "path": stored_source_path(project.workspace, file.path),
            "options": file.options.to_dict(),
            "fingerprint": file.digest,
        }
        revision_id = hashlib.sha256(
            json.dumps(identity, sort_keys=True).encode("utf-8")
        ).hexdigest()
        inputs.append(
            {
                **identity,
                "input_revision_id": revision_id,
                "columns": file.columns,
                "targets": target,
                "first_row": start,
                "row_count": file.count,
            }
        )
        start += file.count
    return {"name": name, "columns": plan.columns, "row_count": plan.count, "inputs": inputs}


def _verify_files(plan, cancel):
    for file in plan.files:
        _check(cancel)
        if fingerprint(file.path) != file.digest:
            raise ReaderError(f"{file.path.name} changed after inspection. Inspect again.")


def publish_bulk(project, plan, name="Combined data", *, cancel=None):
    name = name.strip()
    if not name or len(name) > 80:
        raise ReaderError("Enter a combined source name of 1–80 characters.")
    safe_columns = tuple(csv_safe(c) for c in plan.columns)
    manifest = _manifest(project, plan, name)
    manifest["columns"] = list(safe_columns)
    payload = json.dumps(manifest, sort_keys=True, ensure_ascii=False)
    batch_id = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    folder = project.workspace / "imports"
    if folder.resolve() != project.workspace.resolve() / "imports":
        raise ProjectError("Import output directory is outside the project workspace.")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-_ ")[:36] or "combined"
    destination = folder / f"bulk-{slug}-{batch_id[:16]}.csv"
    store = SourceStore(project)
    with execution_lease(project):
        with _connect(project.database_path, mode="ro") as db:
            store._verify(db, write=True)
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='import_batches'"
            ).fetchone():
                existing = db.execute(
                    "SELECT source_id,fingerprint FROM import_batches WHERE batch_id=?", (batch_id,)
                ).fetchone()
                if existing:
                    row = db.execute(
                        "SELECT * FROM sources WHERE source_id=?", (existing[0],)
                    ).fetchone()
                    if not row:
                        raise ProjectError("The previous batch's saved source is unavailable.")
                    source = store._decode(row)
                    if (
                        source.fingerprint != existing[1]
                        or source.options != ReadOptions()
                        or source.columns != safe_columns
                        or fingerprint(source.path) != existing[1]
                    ):
                        raise ProjectError(
                            "The previous batch source changed. Choose a new batch name."
                        )
                    _check(cancel)
                    return source
        _verify_files(plan, cancel)
        folder.mkdir(exist_ok=True)
        temp = None
        created = False
        try:
            fd, temp_name = tempfile.mkstemp(prefix=".bulk-", suffix=".csv", dir=folder)
            temp = Path(temp_name)

            def iter_mapped_rows():
                for file, target in zip(plan.files, plan.targets, strict=True):
                    _check(cancel)
                    with open_dataset(file.path, file.options) as (columns, rows):
                        if columns != file.columns:
                            raise ReaderError(
                                f"{file.path.name}: columns changed. Inspect again."
                            )
                        count = 0
                        for count, row in enumerate(rows, 1):
                            if count % 256 == 0:
                                _check(cancel)
                            yield _mapped(row, target, plan.columns)
                    if count != file.count:
                        raise ReaderError(
                            f"{file.path.name}: row count changed. Inspect again."
                        )

            with os.fdopen(fd, "wb") as raw_stream:
                hasher = _HashingRawWriter(raw_stream)
                with io.TextIOWrapper(hasher, encoding="utf-8-sig", newline="") as text_stream:
                    write_csv_rows(text_stream, safe_columns, iter_mapped_rows())
                    text_stream.flush()
                digest = hasher.hexdigest()
            _verify_files(plan, cancel)
            if destination.is_symlink():
                raise ProjectError("A symbolic link conflicts with this batch result.")
            if destination.exists():
                if fingerprint(destination) != digest:
                    raise ProjectError("An existing batch file conflicts with this result.")
            else:
                if os.name == "nt":
                    os.rename(temp, destination)
                else:
                    os.link(temp, destination)
                created = True
            with _connect(project.database_path) as db:
                store._verify(db, write=True)
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS import_batches (
                    batch_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id),
                    fingerprint TEXT NOT NULL, manifest_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
                source = store._save(db, destination.resolve(), ReadOptions(), digest, safe_columns)
                for entry in manifest["inputs"]:
                    for row in db.execute(
                        "SELECT source_id,path,read_options FROM sources WHERE fingerprint=?",
                        (entry["fingerprint"],),
                    ):
                        if (
                            row["path"] == entry["path"]
                            and json.loads(row["read_options"]) == entry["options"]
                        ):
                            entry["input_source_id"] = row["source_id"]
                            break
                payload = json.dumps(manifest, sort_keys=True, ensure_ascii=False)
                db.execute(
                    "INSERT INTO import_batches VALUES (?,?,?,?,?)",
                    (
                        batch_id,
                        source.source_id,
                        digest,
                        payload,
                        _now(),
                    ),
                )
                _check(cancel)
            return source
        except BaseException:
            if created:
                destination.unlink(missing_ok=True)
            raise
        finally:
            if temp:
                temp.unlink(missing_ok=True)


def bulk_manifest(project, source_id):
    store = SourceStore(project)
    with _connect(project.database_path, mode="ro") as db:
        store._verify(db)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='import_batches'").fetchone():
            return None
        row = db.execute(
            """SELECT b.manifest_json,s.read_options,s.columns_json FROM import_batches b JOIN sources s
            ON b.source_id=s.source_id AND b.fingerprint=s.fingerprint WHERE s.source_id=?""",
            (source_id,),
        ).fetchone()
    if row:
        manifest = json.loads(row[0])
        if (
            ReadOptions(**json.loads(row[1])) == ReadOptions()
            and json.loads(row[2]) == manifest["columns"]
        ):
            return manifest
    return None


def bulk_origin(project, source_id, row_number):
    manifest = bulk_manifest(project, source_id)
    if manifest is None:
        return None
    for entry in manifest["inputs"]:
        offset = row_number - entry["first_row"]
        if 0 <= offset < entry["row_count"]:
            return {**entry, "source_row": offset + 1}
    return None
