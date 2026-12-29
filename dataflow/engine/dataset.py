"""Immutable in-memory input and row lineage for reusable processing rules."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from dataflow.engine.readers import DEFAULT_OPTIONS, ReaderError, fingerprint, open_dataset

Cell = str | int | Decimal | date | None


def _valid_cell(value):
    if value is None:
        return True
    if isinstance(value, (bool, datetime)):
        return False
    if isinstance(value, Decimal):
        return value.is_finite()
    return isinstance(value, (str, int, date))


@dataclass(frozen=True)
class DataRow:
    source_row: int
    original: tuple[Cell, ...]
    values: tuple[Cell, ...]

    def with_value(self, index, value):
        values = list(self.values)
        values[index] = value
        return replace(self, values=tuple(values))


@dataclass(frozen=True)
class Dataset:
    columns: tuple[str, ...]
    original_columns: tuple[str, ...]
    rows: tuple[DataRow, ...]

    @classmethod
    def from_rows(cls, columns, rows):
        columns = tuple(columns)
        if not columns or any(not isinstance(c, str) or not c.strip() for c in columns):
            raise ReaderError("Dataset columns must be nonempty names.")
        if len(set(columns)) != len(columns):
            raise ReaderError("Dataset column names must be unique.")
        data = []
        for number, row in enumerate(rows, 1):
            values = tuple(row)
            if len(values) != len(columns):
                raise ReaderError(f"Data row {number} does not match the dataset columns.")
            if any(not _valid_cell(value) for value in values):
                raise ReaderError(f"Data row {number} contains an unsupported cell type.")
            data.append(DataRow(number, values, values))
        return cls(columns, columns, tuple(data))

    def with_rows(self, rows, *, columns=None):
        return replace(self, rows=tuple(rows), columns=self.columns if columns is None else tuple(columns))

    def records(self):
        """Return working values as dictionaries, without exposing mutable engine state."""
        return [dict(zip(self.columns, row.values, strict=True)) for row in self.rows]


def load_dataset(path, options=DEFAULT_OPTIONS, *, expected_fingerprint=None, expected_columns=None,
                 check_cancel=None):
    """Load raw values from a stable, read-only source; never mutate the file."""
    source_path = Path(path)
    try:
        st_before = source_path.stat()
        sig_before = (st_before.st_size, st_before.st_mtime_ns)
        before = fingerprint(source_path)
    except OSError as exc:
        raise ReaderError(f"Could not read source file: {exc}") from exc
    if expected_fingerprint is not None and before != expected_fingerprint:
        raise ReaderError(
            "Source changed. Restore the expected file, or save the updated source "
            "and use a pipeline version configured for it. Open SchemaGuard to inspect changes."
        )
    with open_dataset(source_path, options) as (columns, records):
        if expected_columns is not None and tuple(expected_columns) != columns:
            raise ReaderError("Source columns changed. Review and save the source settings again.")

        def checked_rows():
            for number, row in enumerate(records):
                if check_cancel and number % 1024 == 0:
                    check_cancel()
                yield row

        dataset = Dataset.from_rows(columns, checked_rows())
    try:
        st_after = source_path.stat()
        sig_after = (st_after.st_size, st_after.st_mtime_ns)
    except OSError as exc:
        raise ReaderError(f"Source became unavailable during extraction: {exc}") from exc
    if sig_after != sig_before:
        try:
            after = fingerprint(source_path)
        except OSError as exc:
            raise ReaderError(f"Source became unavailable during extraction: {exc}") from exc
        if after != before:
            raise ReaderError("Source changed during extraction. Run again with a stable input.")
    return dataset
