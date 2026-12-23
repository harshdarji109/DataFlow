"""Common read-only tabular input contract used by preview and full scans."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from itertools import islice
from pathlib import Path


class ReaderError(ValueError):
    """A user-correctable input or read option error."""


@dataclass(frozen=True)
class ReadOptions:
    encoding: str = "utf-8-sig"
    delimiter: str = ","
    header_row: int = 1  # zero means generated column names, no header
    sheet: str | None = None
    table: str | None = None

    def to_dict(self):
        return asdict(self)


DEFAULT_OPTIONS = ReadOptions()


@dataclass(frozen=True)
class Preview:
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    truncated: bool


def prepare_rows(records, header_row):
    """Identify headers and enforce rectangular records without silently dropping data."""
    if not isinstance(header_row, int) or header_row < 0:
        raise ReaderError("Header row must be zero or a positive row number.")
    for _ in range(max(0, header_row - 1)):
        next(records, None)
    first = next(records, None)
    if not first or not any(value.strip() for value in first):
        raise ReaderError(
            "No columns found at the selected header row. Check the file and options."
        )
    columns = (
        tuple(value.strip() for value in first)
        if header_row
        else tuple(f"Column {i}" for i in range(1, len(first) + 1))
    )
    if any(not column for column in columns) or len(set(columns)) != len(columns):
        raise ReaderError("Column names must be nonempty and unique. Choose another header row.")

    def rows():
        if not header_row:
            yield tuple(first)
        for number, record in enumerate(records, start=header_row + 1 if header_row else 2):
            if len(record) != len(columns):
                raise ReaderError(
                    f"Record {number} has {len(record)} fields; expected {len(columns)}. "
                    "Check the delimiter or the source row."
                )
            yield tuple(record)

    return columns, rows()


@contextmanager
def open_dataset(path, options=DEFAULT_OPTIONS):
    path = Path(path)
    if not path.is_file():
        raise ReaderError(f"Source file is missing: {path}")
    if path.suffix.lower() == ".csv":
        from dataflow.engine.csv_reader import open_csv

        reader = open_csv
    elif path.suffix.lower() == ".xlsx":
        from dataflow.engine.excel_reader import open_excel

        reader = open_excel
    elif path.suffix.lower() in (".json", ".parquet", ".sqlite", ".sqlite3", ".db"):
        from dataflow.engine.extra_readers import open_json, open_parquet, open_sqlite

        reader = {".json": open_json, ".parquet": open_parquet}.get(
            path.suffix.lower(), open_sqlite
        )
    else:
        raise ReaderError("Choose CSV, XLSX, JSON, Parquet or SQLite data.")
    with reader(path, options) as dataset:
        yield dataset


def preview_dataset(path, options=DEFAULT_OPTIONS, limit=100):
    if not 1 <= limit <= 100:
        raise ReaderError("Preview limit must be between 1 and 100 rows.")
    with open_dataset(path, options) as (columns, records):
        rows = tuple(islice(records, limit + 1))
    return Preview(columns, rows[:limit], len(rows) > limit)


def fingerprint(path):
    """Hash source bytes without writing to the original file."""
    path = Path(path)
    if path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        from dataflow.engine.extra_readers import verify_sqlite_snapshot

        verify_sqlite_snapshot(path)
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
