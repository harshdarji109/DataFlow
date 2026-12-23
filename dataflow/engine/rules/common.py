"""Shared rule contract, strict configuration checks and traceable review events."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from dataflow.engine.dataset import Cell, Dataset
from dataflow.engine.profiling import valid_type


class RuleError(ValueError):
    """An invalid rule configuration or unavailable column."""


@dataclass(frozen=True)
class ReviewEvent:
    source_row: int
    step_id: str
    reason: str
    excluded: bool
    original_columns: tuple[str, ...]
    original_values: tuple[Cell, ...]
    working_columns: tuple[str, ...]
    working_values: tuple[Cell, ...]
    column: str | None = None
    related_row: int | None = None
    code: str = "rule"

    @property
    def original(self):
        return dict(zip(self.original_columns, self.original_values, strict=True))


@dataclass(frozen=True)
class RuleResult:
    dataset: Dataset
    review: tuple[ReviewEvent, ...] = ()
    notes: tuple[str, ...] = ()


def event(dataset, row, step_id, reason, *, excluded=True, column=None, related_row=None,
          code="rule"):
    return ReviewEvent(row.source_row, step_id, reason, excluded, dataset.original_columns,
                       row.original, dataset.columns, row.values, column, related_row, code)


def check_params(params, allowed):
    if not isinstance(params, dict) or any(not isinstance(key, str) for key in params):
        raise RuleError("Rule parameters must be an object with named settings.")
    extra = set(params) - set(allowed)
    if extra:
        raise RuleError(f"Unknown parameter(s): {', '.join(sorted(extra))}.")


def choice(params, name, choices, default=None):
    value = params.get(name, default)
    if value not in choices:
        raise RuleError(f"Choose {name} from: {', '.join(choices)}.")
    return value


def column_index(dataset, column):
    if not isinstance(column, str) or column not in dataset.columns:
        raise RuleError(f"Column '{column}' does not exist.")
    return dataset.columns.index(column)


def column_indices(dataset, columns=None):
    columns = dataset.columns if columns is None else columns
    if not isinstance(columns, (list, tuple)) or not columns:
        raise RuleError("Select at least one column.")
    indices = tuple(column_index(dataset, column) for column in columns)
    if len(set(indices)) != len(indices):
        raise RuleError("Select each column only once.")
    return indices


def missing(value):
    return value is None or isinstance(value, str) and not value.strip()


def number(value):
    """Strict decimal conversion. Reject booleans, infinities and unbounded exponents."""
    if missing(value) or isinstance(value, bool) or not valid_type(str(value), "Decimal"):
        raise RuleError("Expected a finite decimal number.")
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise RuleError("Expected a finite decimal number.") from exc
    if not result.is_finite() or len(result.as_tuple().digits) > 38 or abs(result.adjusted()) > 308:
        raise RuleError("Number exceeds supported precision or range (38 significant digits).")
    return result
