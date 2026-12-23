"""CSV extraction with explicit decoding and no automatic value conversion."""

import csv
from contextlib import contextmanager

from dataflow.engine.readers import DEFAULT_OPTIONS, ReaderError, prepare_rows


@contextmanager
def open_csv(path, options=DEFAULT_OPTIONS):
    if len(options.delimiter) != 1 or options.delimiter in ('\r', '\n', '"', '\x00'):
        raise ReaderError("Choose a valid single-character delimiter.")
    try:
        with open(path, "r", encoding=options.encoding, newline="") as stream:
            records = csv.reader(stream, delimiter=options.delimiter, strict=True)
            # Empty physical lines are ignored; explicit empty fields are retained.
            yield prepare_rows((tuple(row) for row in records if row), options.header_row)
    except (UnicodeError, LookupError, csv.Error, OSError) as exc:
        raise ReaderError(f"Could not read CSV: {exc}. Check encoding and delimiter.") from exc
