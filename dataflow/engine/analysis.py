"""Deterministic configurable group summaries over completed DuckDB snapshots."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext

from dataflow.storage.metadata import ProjectError


def parse_numeric(value):
    try:
        result = Decimal(str(value).strip())
        if (
            not result.is_finite()
            or abs(result.adjusted()) > 308
            or len(result.as_tuple().digits) > 38
        ):
            return None
        return result
    except (InvalidOperation, ValueError):
        return None


def summarize(
    columns,
    rows,
    *,
    group=None,
    measure=None,
    operation="count",
    filter_column=None,
    filter_value=None,
):
    if operation not in ("count", "sum", "average", "min", "max"):
        raise ProjectError("Unsupported aggregation.")
    if any(c is not None and c not in columns for c in (group, measure, filter_column)):
        raise ProjectError("Choose columns from the completed run.")
    if operation != "count" and measure is None:
        raise ProjectError("Select a numeric measure.")
    gi = columns.index(group) if group is not None else None
    mi = columns.index(measure) if measure is not None else None
    fi = columns.index(filter_column) if filter_column is not None else None
    groups = defaultdict(lambda: [0, None])
    matched = skipped = 0
    overall = [0, None]

    def accumulate(state, value):
        count, aggregate = state
        state[0] = count + 1
        if aggregate is None:
            state[1] = value
        elif operation == "min":
            state[1] = min(aggregate, value)
        elif operation == "max":
            state[1] = max(aggregate, value)
        elif operation != "count":
            state[1] = aggregate + value

    with localcontext() as ctx:
        ctx.prec = 700
        for row in rows:
            if fi is not None and row[fi] != filter_value:
                continue
            matched += 1
            key = row[gi] if gi is not None else "All rows"
            state = groups[key]
            value = 1
            if operation != "count":
                value = parse_numeric(row[mi])
                if value is None:
                    skipped += 1
                    continue
            accumulate(state, value)
            accumulate(overall, value)

    def calc(state):
        count, aggregate = state
        if operation == "count":
            return count
        if operation == "average" and count:
            with localcontext() as ctx:
                ctx.prec = 38
                return aggregate / count
        return aggregate

    total = calc(overall)
    result = [(key, calc(state)) for key, state in groups.items()]
    result.sort(
        key=lambda item: (item[1] is not None, item[1] if item[1] is not None else 0), reverse=True
    )
    return matched, skipped, total, result
