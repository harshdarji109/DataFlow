"""Read modern Excel workbooks without changing sheets, formulas, or files."""

from contextlib import contextmanager
from datetime import date, datetime, time
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from dataflow.engine.readers import DEFAULT_OPTIONS, ReaderError, prepare_rows

_MAX_ZIP_ENTRIES = 5_000
_MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
_MAX_COMPRESSION_RATIO = 100
_RATIO_CHECK_THRESHOLD = 1024 * 1024


class _GuardedZipStream:
    def __init__(self, stream, compress_size, remaining_budget):
        self._stream = stream
        self._compress_size = compress_size
        self._remaining_budget = remaining_budget
        self.read_bytes = 0
        self._tail = b""

    def read(self, size=-1):
        chunk = self._stream.read(size if size and size > 0 else 65536)
        if not chunk:
            return chunk
        self.read_bytes += len(chunk)
        if self.read_bytes > self._remaining_budget:
            raise ReaderError("Excel workbook exceeds maximum uncompressed size.")
        if self.read_bytes > _RATIO_CHECK_THRESHOLD and (
            self._compress_size <= 0 or (self.read_bytes / self._compress_size) > _MAX_COMPRESSION_RATIO
        ):
            raise ReaderError("Excel workbook compression ratio exceeds safety limit.")
        window = (self._tail + chunk).lower()
        if b"<!doctype" in window or b"<!entity" in window:
            raise ReaderError("Excel workbook contains disallowed XML declarations.")
        self._tail = chunk[-16:]
        return chunk


def _validate_xlsx(path):
    with ZipFile(path, "r") as archive:
        infos = archive.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise ReaderError("Excel workbook contains too many archive entries.")
        declared_total = 0
        for info in infos:
            declared_total += info.file_size
            if declared_total > _MAX_UNCOMPRESSED_BYTES:
                raise ReaderError("Excel workbook exceeds maximum uncompressed size.")
            if info.file_size > _RATIO_CHECK_THRESHOLD and (
                info.compress_size <= 0 or (info.file_size / info.compress_size) > _MAX_COMPRESSION_RATIO
            ):
                raise ReaderError("Excel workbook compression ratio exceeds safety limit.")
        actual_total = 0
        for info in infos:
            if not info.filename.lower().endswith((".xml", ".rels")):
                actual_total += info.file_size
                if actual_total > _MAX_UNCOMPRESSED_BYTES:
                    raise ReaderError("Excel workbook exceeds maximum uncompressed size.")
                continue
            remaining = _MAX_UNCOMPRESSED_BYTES - actual_total
            with archive.open(info, "r") as raw:
                guarded = _GuardedZipStream(raw, info.compress_size, remaining)
                for _event, elem in DefusedET.iterparse(
                    guarded,
                    events=("start",),
                    forbid_dtd=True,
                    forbid_entities=True,
                    forbid_external=True,
                ):
                    elem.clear()
                actual_total += guarded.read_bytes


@contextmanager
def _workbook(path):
    try:
        _validate_xlsx(path)
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            yield workbook
        finally:
            workbook.close()
    except (
        OSError,
        BadZipFile,
        InvalidFileException,
        ValueError,
        KeyError,
        TypeError,
        ParseError,
        DefusedXmlException,
    ) as exc:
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
        return f"-{abs(value):0{len(fmt)}d}" if value < 0 else f"{value:0{len(fmt)}d}"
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
