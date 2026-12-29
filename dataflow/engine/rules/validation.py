"""Phase 10: required fields, types, ranges, date formats, patterns and allowed values."""

import re
from datetime import date, datetime
from decimal import localcontext
from re import _parser as _re_parser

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

_MAX_PATTERN_LENGTH = 500
_MAX_REGEX_CELL_LENGTH = 10_000
_REPEAT_OPS = tuple(
    op
    for name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")
    if (op := getattr(_re_parser, name, None)) is not None
)


def _check_redos_ast(subpattern, *, in_repeat=False):
    for op, av in subpattern:
        if op in _REPEAT_OPS:
            _low, high, inner = av
            if in_repeat:
                raise RuleError("Regular expression contains nested quantifiers.")
            is_multi = high == _re_parser.MAXREPEAT or high > 1
            _check_redos_ast(inner, in_repeat=in_repeat or is_multi)
        elif op == _re_parser.SUBPATTERN:
            _check_redos_ast(av[-1], in_repeat=in_repeat)
        elif op == _re_parser.BRANCH:
            if in_repeat:
                raise RuleError("Regular expression contains an ambiguous repeated branch.")
            for branch in av[1]:
                _check_redos_ast(branch, in_repeat=False)
        elif op in (_re_parser.ASSERT, _re_parser.ASSERT_NOT):
            _check_redos_ast(av[1], in_repeat=in_repeat)


def apply(dataset, params, step_id="validation"):
    check_params(params, ("column", "check", "type", "date_format", "min", "max", "pattern",
                          "values", "on_failure", "required", "other_column", "comparison", "comparison_type", "left", "right", "tolerance"))
    column = params.get("column")
    index = column_index(dataset, column)
    check = choice(params, "check", ("required", "type", "range", "date", "regex", "allowed", "compare", "product"))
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
        raw_pattern = params.get("pattern")
        if not isinstance(raw_pattern, str) or not raw_pattern:
            raise RuleError("Enter a regular expression pattern.")
        if len(raw_pattern) > _MAX_PATTERN_LENGTH:
            raise RuleError(
                f"Regular expression pattern must not exceed {_MAX_PATTERN_LENGTH} characters."
            )
        try:
            parsed = _re_parser.parse(raw_pattern)
            _check_redos_ast(parsed)
            pattern = re.compile(raw_pattern)
        except re.error as exc:
            raise RuleError(f"Invalid regular expression: {exc}") from exc
    elif check == "allowed":
        values = params.get("values")
        if not isinstance(values, (list, tuple)) or not values or any(not isinstance(v, str) for v in values):
            raise RuleError("Provide a nonempty list of allowed text values.")
        allowed = set(values)

    other = left = right = tolerance = comparison = comparison_type = None
    if check == "compare":
        other = column_index(dataset, params.get("other_column"))
        comparison = choice(params, "comparison", ("eq", "lt", "lte", "gt", "gte"))
        comparison_type = choice(params, "comparison_type", ("Number", "Date", "Text"), "Number")
        if comparison_type == "Date" and date_format not in DATE_FORMATS:
            raise RuleError("Select an explicit date format for comparison.")
    elif check == "product":
        left = column_index(dataset, params.get("left"))
        right = column_index(dataset, params.get("right"))
        tolerance = number(params.get("tolerance", "0"))
        if tolerance < 0:
            raise RuleError("Tolerance cannot be negative.")

    def cross_issue(row):
        value = row.values[index]
        operands = (value, row.values[other]) if check == "compare" else (value, row.values[left], row.values[right])
        if any(missing(v) for v in operands):
            return "Required comparison value is missing." if required else None
        try:
            if check == "product":
                with localcontext() as ctx:
                    ctx.prec = 80
                    valid = abs(number(operands[0]) - number(operands[1]) * number(operands[2])) <= tolerance
            else:
                if comparison_type == "Number":
                    a, b = map(number, operands)
                elif comparison_type == "Date":
                    a, b = (
                        v
                        if isinstance(v, date) and not isinstance(v, datetime)
                        else datetime.strptime(str(v).strip(), date_format).date()
                        for v in operands
                    )
                else:
                    a, b = map(str, operands)
                valid = {"eq": a == b, "lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[comparison]
        except (ValueError, RuleError):
            return "Invalid comparison operand."
        return None if valid else "Cross-column validation failed."

    def issue(value):
        if missing(value):
            return "Required value is missing." if check == "required" or required else None
        text = str(value)
        if check in ("type", "date"):
            if kind == "Date" and isinstance(value, date) and not isinstance(value, datetime):
                return None
            if not valid_type(text, kind, date_format):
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
        if check == "regex":
            if len(text) > _MAX_REGEX_CELL_LENGTH:
                return f"Value exceeds maximum length ({_MAX_REGEX_CELL_LENGTH:,} characters) for pattern validation."
            if not pattern.fullmatch(text):
                return "Value does not match the required pattern."
        if check == "allowed" and text not in allowed:
            return "Value is not in the allowed list."
        return None

    kept, review = [], []
    for row in dataset.rows:
        reason = cross_issue(row) if check in ("compare", "product") else issue(row.values[index])
        if reason:
            review.append(event(dataset, row, step_id, reason, excluded=policy == "exclude",
                                column=column, code="invalid"))
            if policy == "exclude":
                continue
        kept.append(row)
    return RuleResult(dataset.with_rows(kept), tuple(review))
