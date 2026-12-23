"""Phase 9: explicit keep, replace, and exclude policies for missing cells."""

from dataflow.engine.rules.common import (
    RuleError,
    RuleResult,
    check_params,
    choice,
    column_indices,
    event,
    missing,
)


def apply(dataset, params, step_id="missing_values"):
    check_params(params, ("columns", "action", "value"))
    indices = column_indices(dataset, params.get("columns"))
    action = choice(params, "action", ("keep", "replace", "exclude"), "keep")
    replacement = params.get("value")
    if action == "replace" and (not isinstance(replacement, (str, int)) or isinstance(replacement, bool)
                                or missing(replacement)):
        raise RuleError("Provide a nonblank replacement value (text or integer).")
    kept, review, replaced, missing_rows = [], [], 0, 0
    for row in dataset.rows:
        absent = [index for index in indices if missing(row.values[index])]
        if absent:
            missing_rows += 1
            if action == "exclude":
                names = ", ".join(dataset.columns[index] for index in absent)
                review.append(event(dataset, row, step_id, f"Missing value in: {names}.",
                                    column=dataset.columns[absent[0]], code="missing"))
                continue
            if action == "replace":
                for index in absent:
                    row = row.with_value(index, replacement)
                    replaced += 1
        kept.append(row)
    return RuleResult(dataset.with_rows(kept), tuple(review),
                      (f"Rows with missing selected values: {missing_rows}", f"Cells replaced: {replaced}"))
