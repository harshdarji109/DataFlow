"""Full-scan statistics and advisory type inference; no source values are modified."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from dataflow.engine.numbers import parse_bounded_decimal
from dataflow.engine.readers import DEFAULT_OPTIONS, ReaderError, open_dataset

TYPES = ("Text", "Integer", "Decimal", "Date")
_TYPES_BY_CASEFOLD = {kind.casefold(): kind for kind in TYPES}
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d")
INTEGER = re.compile(r"[+-]?[0-9]+\Z")
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
LEADING_ZERO = re.compile(r"[+-]?0[0-9]+\Z")


@dataclass(frozen=True)
class Example:
    row: int
    value: str
    reason: str


@dataclass(frozen=True)
class ColumnProfile:
    name: str
    missing: int
    distinct: int
    suggested_type: str
    selected_type: str
    invalid: int
    ambiguous_dates: int
    spelling_groups: int
    examples: tuple[Example, ...]


@dataclass(frozen=True)
class DatasetProfile:
    row_count: int
    column_count: int
    duplicate_rows: int
    columns: tuple[ColumnProfile, ...]
    duplicate_examples: tuple[Example, ...]


def _date_matches(value):
    matches = set()
    if not re.fullmatch(r"[0-9]{1,4}[-/][0-9]{1,2}[-/][0-9]{1,4}", value):
        return matches
    for pattern in DATE_FORMATS:
        try:
            matches.add(datetime.strptime(value, pattern).date())
        except ValueError:
            continue
    return matches


def valid_type(value, kind, date_format=""):
    value = value.strip()
    if kind == "Text" or not value:
        return True
    if kind == "Integer":
        return bool(INTEGER.fullmatch(value))
    if kind == "Decimal":
        return bool(DECIMAL.fullmatch(value)) and parse_bounded_decimal(value) is not None
    if kind == "Date":
        if date_format:
            try:
                datetime.strptime(value, date_format)
                return True
            except ValueError:
                return False
        return len(_date_matches(value)) == 1
    raise ReaderError(f"Unknown column type: {kind}")


def suggest_type(values):
    """Suggest a type at 80% agreement; protect numeric-looking identifiers."""
    total = sum(values.values())
    if not total or any(LEADING_ZERO.fullmatch(value.strip()) for value in values):
        return "Text"
    integer_count = sum(count for value, count in values.items() if valid_type(value, "Integer"))
    decimal_count = sum(count for value, count in values.items() if valid_type(value, "Decimal"))
    if decimal_count > integer_count and decimal_count * 5 >= total * 4:
        return "Decimal"
    for kind in ("Integer", "Decimal", "Date"):
        matching = sum(
            count for value, count in values.items()
            if (bool(_date_matches(value.strip())) if kind == "Date" else valid_type(value, kind))
        )
        if matching * 5 >= total * 4:
            return kind
    return "Text"


def profile_dataset(path, options=DEFAULT_OPTIONS, overrides=None):
    """Scan every row, report exact duplicate and distinct counts, and bounded examples."""
    with open_dataset(path, options) as (columns, records):
        return profile_records(columns, records, overrides)


def profile_records(columns, records, overrides=None):
    """The same quality metrics for imported data and processed snapshots."""
    overrides = overrides or {}
    unknown = set(overrides) - set(columns)
    if unknown:
        raise ReaderError(f"Saved type settings reference missing columns: {', '.join(unknown)}")
    counts = [Counter() for _ in columns]
    first_rows = [{} for _ in columns]
    missing = [0] * len(columns)
    missing_examples = [[] for _ in columns]
    seen = {}
    duplicates = []
    duplicate_count = row_count = 0
    for row_count, row in enumerate(records, 1):
        row = tuple("" if value is None else str(value) for value in row)
        if row in seen:
            duplicate_count += 1
            if len(duplicates) < 10:
                duplicates.append(Example(row_count, "", f"Exact repeat of row {seen[row]}"))
        else:
            seen[row] = row_count
        for index, value in enumerate(row):
            if not value.strip():
                missing[index] += 1
                if len(missing_examples[index]) < 5:
                    missing_examples[index].append(Example(row_count, value, "Missing value"))
            else:
                counts[index][value] += 1
                first_rows[index].setdefault(value, row_count)

    profiles = []
    for index, column in enumerate(columns):
        values = counts[index]
        suggested = suggest_type(values)
        setting = overrides.get(column, {})
        raw_kind = setting.get("type", suggested)
        kind = (
            _TYPES_BY_CASEFOLD.get(raw_kind.casefold(), raw_kind)
            if isinstance(raw_kind, str)
            else raw_kind
        )
        date_format = setting.get("date_format", "")
        if kind not in TYPES or (date_format and date_format not in DATE_FORMATS):
            raise ReaderError(f"Invalid type or date format setting for {column}.")
        invalid = ambiguous = 0
        examples = missing_examples[index]
        invalid_examples = []
        variants = defaultdict(list)
        for value, count in values.items():
            row = first_rows[index][value]
            ambiguous_date = len(_date_matches(value.strip())) > 1 if kind == "Date" else False
            if ambiguous_date and not date_format:
                ambiguous += count
            if not valid_type(value, kind, date_format):
                invalid += count
                if len(invalid_examples) < 5:
                    reason = "Ambiguous date; choose a date format" if ambiguous_date and not date_format else f"Invalid {kind.lower()}"
                    invalid_examples.append(Example(row, value, reason))
            if kind == "Text":
                variants[value.strip().casefold()].append(value)
        groups = [group for group in variants.values() if len(group) > 1]
        variant_examples = []
        for group in groups[:5]:
            for value in group[:3]:
                variant_examples.append(Example(first_rows[index][value], value, "Case/space variant"))
        profiles.append(ColumnProfile(
            column, missing[index], len(values), suggested, kind, invalid, ambiguous,
            len(groups), tuple(examples + invalid_examples + variant_examples),
        ))
    return DatasetProfile(row_count, len(columns), duplicate_count, tuple(profiles), tuple(duplicates))
