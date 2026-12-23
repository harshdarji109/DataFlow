"""Read modern Excel workbooks without changing sheets, formulas, or files."""

from contextlib import contextmanager
from datetime import date, datetime, time
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from dataflow.engine.readers import DEFAULT_OPTIONS, ReaderError, prepare_rows


@contextmanager
def _workbook(path):
    try:
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            yield workbook
        finally:
            workbook.close()
    except (OSError, BadZipFile, InvalidFileException, ValueError, KeyError, TypeError, ParseError) as exc:
        if isinstance(exc, ReaderError):
            raise
        raise ReaderError(f"Could not read Excel workbook: {exc}") from exc


def list_sheets(path):
    with _workbook(path) as workbook:
        return tuple(workbook.sheetnames)


def _cell_text(cell):
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, (date, datetime, time)):
        if isinstance(value, datetime) and value.time() == time():
            return value.date().isoformat()
        return value.isoformat()
    # Respect the common Excel ID display format (e.g. 0000); never guess other formats.
    fmt = getattr(cell, "number_format", "") or ""
    if isinstance(value, int) and not isinstance(value, bool) and fmt and set(fmt) == {"0"}:
        return str(value).zfill(len(fmt))
    return str(value)


@contextmanager
def open_excel(path, options=DEFAULT_OPTIONS):
    with _workbook(path) as workbook:
        name = options.sheet or workbook.sheetnames[0]
        if name not in workbook.sheetnames:
            raise ReaderError(f"Worksheet '{name}' was not found. Choose an existing sheet.")
        sheet = workbook[name]
        raw = iter(sheet.iter_rows())
        # Worksheet dimensions may include formatted empty cells. Use the header width,
        # reject nonempty cells beyond it, and retain interior blank data rows.
        def records():
            width = None
            pending = 0
            for index, row in enumerate(raw, 1):
                values = tuple(_cell_text(cell) for cell in row)
                if index < max(1, options.header_row):
                    yield values
                    continue
                if width is None:
                    width = len(values)
                    while options.header_row and width and not values[width - 1].strip():
                        width -= 1
                    yield values[:width]
                    continue
                if any(value.strip() for value in values[width:]):
                    raise ReaderError(f"Worksheet row {index} contains values beyond the header.")
                values = values[:width] + ("",) * max(0, width - len(values))
                if not any(value.strip() for value in values):
                    pending += 1
                    continue
                for _ in range(pending):
                    yield ("",) * width
                pending = 0
                yield values

        yield prepare_rows(records(), options.header_row)
