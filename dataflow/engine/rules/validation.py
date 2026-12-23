"""Phase 10: required fields, types, ranges, date formats, patterns and allowed values."""

import re

from dataflow.engine.profiling import DATE_FORMATS, TYPES, valid_type
from dataflow.engine.rules.common import (
    RuleError,
    RuleResult,
    check_params,
    choice,
    column_index,
    event,
    missing,
    number,
)


def apply(dataset, params, step_id="validation"):
    check_params(params, ("column", "check", "type", "date_format", "min", "max", "pattern",
                          "values", "on_failure", "required"))
    column = params.get("column")
    index = column_index(dataset, column)
    check = choice(params, "check", ("required", "type", "range", "date", "regex", "allowed"))
    policy = choice(params, "on_failure", ("exclude", "flag"), "exclude")
    required = params.get("required", False)
    if not isinstance(required, bool):
        raise RuleError("The required setting must be true or false.")
    kind = "Date" if check == "date" else params.get("type", "Text")
    date_format = params.get("date_format", "")
    if check in ("type", "date") and (kind not in TYPES or date_format not in ("", *DATE_FORMATS)):
        raise RuleError("Choose a supported expected type and date format.")
    low = high = pattern = allowed = None
    if check == "range":
        low = number(params["min"]) if params.get("min") is not None else None
        high = number(params["max"]) if params.get("max") is not None else None
        if low is None and high is None:
            raise RuleError("Set at least one numeric range bound.")
        if low is not None and high is not None and low > high:
            raise RuleError("Minimum cannot exceed maximum.")
    elif check == "regex":
        if not isinstance(params.get("pattern"), str) or not params["pattern"]:
            raise RuleError("Enter a regular expression pattern.")
        try:
            pattern = re.compile(params["pattern"])
        except re.error as exc:
            raise RuleError(f"Invalid regular expression: {exc}") from exc
    elif check == "allowed":
        values = params.get("values")
        if not isinstance(values, (list, tuple)) or not values or any(not isinstance(v, str) for v in values):
            raise RuleError("Provide a nonempty list of allowed text values.")
        allowed = set(values)

    def issue(value):
        if missing(value):
            return "Required value is missing." if check == "required" or required else None
        text = str(value)
        if check in ("type", "date") and not valid_type(text, kind, date_format):
            return f"Expected {kind.lower()} value" + (f" using format {date_format}." if date_format else ".")
        if check == "range":
            try:
                numeric = number(value)
            except RuleError:
                return "Expected a finite number for range validation."
            if low is not None and numeric < low:
                return f"Value is below minimum {low}."
            if high is not None and numeric > high:
                return f"Value exceeds maximum {high}."
        if check == "regex" and not pattern.fullmatch(text):
            return "Value does not match the required pattern."
        if check == "allowed" and text not in allowed:
            return "Value is not in the allowed list."
        return None

    kept, review = [], []
    for row in dataset.rows:
        reason = issue(row.values[index])
        if reason:
            review.append(event(dataset, row, step_id, reason, excluded=policy == "exclude",
                                column=column, code="invalid"))
            if policy == "exclude":
                continue
        kept.append(row)
    return RuleResult(dataset.with_rows(kept), tuple(review))
