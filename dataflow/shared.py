"""Shared lightweight helpers for CSV safety, atomic file writes, and mapping parsing."""

import csv
import os
import re
import tempfile
from collections.abc import Callable, Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NEGATIVE_NUM = re.compile(r"-\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\Z")


def csv_safe(value: Any) -> str:
    """Neutralize CSV formula prefixes while preserving plain negative numeric literals."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float, Decimal)):
        text = str(value)
        if text.startswith(FORMULA_PREFIXES) and not _PLAIN_NEGATIVE_NUM.fullmatch(text):
            return "'" + text
        return text
    text = str(value)
    if text.startswith(FORMULA_PREFIXES) and not _PLAIN_NEGATIVE_NUM.fullmatch(text):
        return "'" + text
    return text


def write_csv_rows(
    target: Any,
    headers: Iterable[Any] | None,
    rows: Iterable[Iterable[Any]],
    *,
    encoding: str = "utf-8-sig",
) -> tuple[tuple[str, ...] | None, int]:
    """Write CSV headers and rows with every cell passed through ``csv_safe``."""

    def _write_to_stream(stream: Any) -> tuple[tuple[str, ...] | None, int]:
        writer = csv.writer(stream)
        safe_headers: tuple[str, ...] | None = None
        if headers is not None:
            safe_headers = tuple(csv_safe(cell) for cell in headers)
            writer.writerow(safe_headers)
        count = 0
        for row in rows:
            writer.writerow([csv_safe(cell) for cell in row])
            count += 1
        return safe_headers, count

    if hasattr(target, "write"):
        return _write_to_stream(target)
    with Path(target).open("w", encoding=encoding, newline="") as stream:
        return _write_to_stream(stream)


def atomic_write_file(
    destination: str | os.PathLike[str],
    write: Callable[[Path], Any],
    *,
    overwrite: bool = False,
    error_cls: type[Exception] = RuntimeError,
    exists_message: str | None = None,
) -> Path:
    """Write via a sibling temporary file and atomically move into ``destination``."""
    destination = Path(destination).resolve()
    message = exists_message or f"{destination.name} already exists. Choose a new file name."
    if destination.exists() and not overwrite:
        raise error_cls(message)
    fd, name = tempfile.mkstemp(
        prefix=f".{destination.stem or 'tmp'}-",
        suffix=destination.suffix,
        dir=destination.parent,
    )
    os.close(fd)
    temp = Path(name)
    try:
        write(temp)
        if overwrite:
            os.replace(temp, destination)
        elif os.name == "nt":
            try:
                os.rename(temp, destination)
            except FileExistsError as exc:
                raise error_cls(message) from exc
        else:
            try:
                os.link(temp, destination)
            except FileExistsError as exc:
                raise error_cls(message) from exc
    finally:
        temp.unlink(missing_ok=True)
    return destination


def parse_key_value_lines(text: str, *, direction_label: str = "old=new") -> dict[str, str]:
    """Parse unique ``key=value`` mapping lines, rejecting blank keys/values or duplicates."""
    mapping: dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        if not raw_line.strip():
            continue
        left, sep, right = raw_line.partition("=")
        left_clean = left.strip()
        right_clean = right.strip()
        if not sep or not left_clean or not right_clean or left_clean in mapping:
            raise ValueError(
                f"Use unique {direction_label} mapping lines with nonblank names."
            )
        mapping[left_clean] = right_clean
    return mapping
