"""Phase 8: exact duplicate detection and configurable key conflict handling."""

from dataflow.engine.rules.common import RuleResult, check_params, choice, column_indices, event


def apply(dataset, params, step_id="duplicates"):
    check_params(params, ("columns", "key_conflicts"))
    indices = column_indices(dataset, params.get("columns"))
    policy = choice(params, "key_conflicts", ("flag", "exclude"), "flag")
    seen = {}
    exact = {}
    kept, review = [], []
    for row in dataset.rows:
        key = tuple(row.values[index] for index in indices)
        if row.values in exact:
            review.append(event(dataset, row, step_id, f"Exact duplicate of row {exact[row.values]}.",
                                related_row=exact[row.values], code="duplicate"))
            continue
        previous = seen.get(key)
        if previous is not None:
            review.append(event(dataset, row, step_id, f"Selected key conflicts with row {previous}.",
                                related_row=previous, excluded=policy == "exclude", code="key_conflict"))
            if policy == "exclude":
                continue
        else:
            seen[key] = row.source_row
        exact[row.values] = row.source_row
        kept.append(row)
    return RuleResult(dataset.with_rows(kept), tuple(review))
