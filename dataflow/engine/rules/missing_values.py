"""Phase 9: explicit keep, replace, and exclude policies for missing cells."""

from collections import Counter
from decimal import localcontext
from statistics import median

from dataflow.engine.rules.common import (
    RuleError,
    RuleResult,
    check_params,
    choice,
    column_indices,
    event,
    missing,
    number,
)


def apply(dataset, params, step_id="missing_values"):
    check_params(params, ("columns", "action", "value"))
    indices = column_indices(dataset, params.get("columns"))
    action = choice(params, "action", ("keep", "replace", "exclude", "median", "mode"), "keep")
    replacement = params.get("value")
    if action == "replace" and (not isinstance(replacement, (str, int)) or isinstance(replacement, bool)
                                or missing(replacement)):
        raise RuleError("Provide a nonblank replacement value (text or integer).")
    kept, review, replaced, missing_rows = [], [], 0, 0
    replacements = {}
    if action in ("median", "mode"):
        for index in indices:
            values = [row.values[index] for row in dataset.rows if not missing(row.values[index])]
            if len(values) == len(dataset.rows):
                continue
            if not values:
                raise RuleError(f"No observed values for {dataset.columns[index]}.")
            if action == "median":
                with localcontext() as ctx:
                    ctx.prec = 38
                    replacements[index] = number(median([number(value) for value in values]))
            else:
                replacements[index] = Counter(values).most_common(1)[0][0]
    for row in dataset.rows:
        absent = [index for index in indices if missing(row.values[index])]
        if absent:
            missing_rows += 1
            if action == "exclude":
                names = ", ".join(dataset.columns[index] for index in absent)
                review.append(event(dataset, row, step_id, f"Missing value in: {names}.",
                                    column=dataset.columns[absent[0]], code="missing"))
                continue
            if action in ("replace", "median", "mode"):
                for index in absent:
                    row = row.with_value(index, replacement if action == "replace" else replacements[index])
                    replaced += 1
        kept.append(row)
    return RuleResult(dataset.with_rows(kept), tuple(review),
                      (f"Rows with missing selected values: {missing_rows}", f"Cells replaced: {replaced}"))
