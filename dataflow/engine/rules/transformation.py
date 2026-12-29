"""Phase 11: explicit text, schema, filter, cast and arithmetic transformations."""

from dataclasses import replace
from datetime import date, datetime
from decimal import DecimalException, Inexact, localcontext

from dataflow.engine.profiling import DATE_FORMATS, TYPES, _date_matches, valid_type
from dataflow.engine.rules.common import (
    RuleError,
    RuleResult,
    check_params,
    choice,
    column_index,
    column_indices,
    event,
    missing,
    number,
)


def _text(dataset, params, step_id):
    check_params(params, ("mode", "columns", "operation", "mapping"))
    indices = column_indices(dataset, params.get("columns"))
    operation = choice(params, "operation", ("trim", "lower", "upper", "title", "map"))
    mapping = {}
    if operation == "map":
        supplied = params.get("mapping")
        if not isinstance(supplied, dict) or not supplied:
            raise RuleError("Provide a spelling map with source and approved text values.")
        for original, canonical in supplied.items():
            if not isinstance(original, str) or not isinstance(canonical, str) or missing(original) or missing(canonical):
                raise RuleError("Spelling map keys and values must be nonblank text.")
            key = original.strip().casefold()
            if key in mapping and mapping[key] != canonical:
                raise RuleError("Conflicting spelling mappings after case/space normalization.")
            mapping[key] = canonical
    changed = 0
    rows = []
    for row in dataset.rows:
        for index in indices:
            value = row.values[index]
            if not isinstance(value, str) or missing(value):
                continue
            result = mapping.get(value.strip().casefold(), value.strip()) if operation == "map" else (
                value.strip() if operation == "trim" else getattr(value, operation)()
            )
            if result != value:
                row = row.with_value(index, result)
                changed += 1
        rows.append(row)
    return RuleResult(dataset.with_rows(rows), notes=(f"Cells changed: {changed}",))


def _rename(dataset, params, step_id):
    check_params(params, ("mode", "mapping"))
    mapping = params.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise RuleError("Provide a mapping of existing names to new column names.")
    for original, new in mapping.items():
        column_index(dataset, original)
        if not isinstance(new, str) or not new.strip() or new != new.strip():
            raise RuleError("New column names must be nonblank and have no surrounding spaces.")
    columns = tuple(mapping.get(column, column) for column in dataset.columns)
    if len(set(columns)) != len(columns):
        raise RuleError("Renaming would create duplicate column names.")
    return RuleResult(dataset.with_rows(dataset.rows, columns=columns))


def _filter(dataset, params, step_id):
    check_params(params, ("mode", "column", "operator", "value"))
    column = params.get("column")
    index = column_index(dataset, column)
    op = choice(params, "operator", ("equals", "not_equals", "contains", "gt", "gte", "lt", "lte",
                                      "missing", "not_missing"))
    reference = params.get("value")
    if op in ("equals", "not_equals", "contains") and not isinstance(reference, (str, int)):
        raise RuleError("Provide a comparison value.")
    numeric = number(reference) if op in ("gt", "gte", "lt", "lte") else None

    def matches(value):
        if op == "missing":
            return missing(value)
        if op == "not_missing":
            return not missing(value)
        if op == "equals":
            return not missing(value) and str(value) == str(reference)
        if op == "not_equals":
            return ("" if value is None else str(value)) != str(reference)
        if op == "contains":
            return not missing(value) and str(reference) in str(value)
        val = number(value)
        return {"gt": val > numeric, "gte": val >= numeric,
                "lt": val < numeric, "lte": val <= numeric}[op]

    kept, review = [], []
    for row in dataset.rows:
        try:
            keep = matches(row.values[index])
        except RuleError:
            review.append(event(dataset, row, step_id, "Cannot evaluate numeric filter.", column=column,
                                code="filter_invalid"))
            continue
        if keep:
            kept.append(row)
        else:
            review.append(event(dataset, row, step_id, "Filtered out by configured condition.",
                                column=column, code="filtered"))
    return RuleResult(dataset.with_rows(kept), tuple(review))


def _derive(dataset, params, step_id):
    check_params(params, ("mode", "new_column", "left", "right", "constant", "operator", "factor", "type"))
    name = params.get("new_column")
    if not isinstance(name, str) or not name.strip() or name != name.strip() or name in dataset.columns:
        raise RuleError("Choose a new, unique column name without surrounding spaces.")
    left = column_index(dataset, params.get("left"))
    if ("right" in params) == ("constant" in params):
        raise RuleError("Choose exactly one right-hand column or numeric constant.")
    right = column_index(dataset, params["right"]) if "right" in params else None
    constant = number(params["constant"]) if right is None else None
    operator = choice(params, "operator", ("add", "subtract", "multiply", "divide"))
    kind = choice(params, "type", ("Decimal", "Integer"), "Decimal")
    factor = number(params.get("factor", "1"))
    rows, review = [], []
    for row in dataset.rows:
        try:
            a = number(row.values[left])
            b = constant if right is None else number(row.values[right])
            with localcontext() as context:
                context.prec = 38
                context.traps[Inexact] = operator != "divide" or kind == "Integer"
                if operator == "add":
                    value = a + b
                elif operator == "subtract":
                    value = a - b
                elif operator == "multiply":
                    value = a * b
                else:
                    value = a / b
                value *= factor
            value = number(value)
            if kind == "Integer":
                if value != value.to_integral_value():
                    raise RuleError("Calculated value is not an exact integer.")
                value = int(value)
        except (RuleError, DecimalException) as exc:
            review.append(event(dataset, row, step_id, f"Cannot calculate '{name}': {exc}", code="derive_error"))
            continue
        rows.append(replace(row, values=(*row.values, value)))
    return RuleResult(dataset.with_rows(rows, columns=(*dataset.columns, name)), tuple(review))


def _cast(dataset, params, step_id):
    check_params(params, ("mode", "column", "type", "date_format"))
    column = params.get("column")
    index = column_index(dataset, column)
    kind = choice(params, "type", TYPES)
    fmt = params.get("date_format", "")
    if fmt not in ("", *DATE_FORMATS):
        raise RuleError("Choose a supported date format.")
    rows, review = [], []
    for row in dataset.rows:
        value = row.values[index]
        try:
            if missing(value):
                converted = None
            elif kind == "Text":
                converted = str(value)
            elif kind == "Integer" and valid_type(str(value), kind):
                converted = int(number(value))
            elif kind == "Decimal":
                converted = number(value)
            elif kind == "Date":
                if isinstance(value, date) and not isinstance(value, datetime):
                    converted = value
                elif valid_type(str(value), kind, fmt):
                    converted = (
                        datetime.strptime(str(value).strip(), fmt).date()
                        if fmt
                        else next(iter(_date_matches(str(value).strip())))
                    )
                else:
                    raise RuleError(f"Cannot convert to {kind.lower()}.")
            else:
                raise RuleError(f"Cannot convert to {kind.lower()}.")
        except (RuleError, ValueError) as exc:
            review.append(event(dataset, row, step_id, str(exc), column=column, code="cast_error"))
            continue
        rows.append(row.with_value(index, converted))
    return RuleResult(dataset.with_rows(rows), tuple(review))


def apply(dataset, params, step_id="transformation"):
    if not isinstance(params, dict):
        raise RuleError("Transformation parameters must be an object.")
    mode = choice(params, "mode", ("text", "rename", "filter", "derive", "cast"))
    return {"text": _text, "rename": _rename, "filter": _filter, "derive": _derive,
            "cast": _cast}[mode](dataset, params, step_id)
