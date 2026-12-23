"""Deterministic configurable group summaries over completed DuckDB snapshots."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext

from dataflow.storage.metadata import ProjectError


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
    groups = defaultdict(list)
    matched = skipped = 0
    for row in rows:
        if fi is not None and row[fi] != filter_value:
            continue
        matched += 1
        key = row[gi] if gi is not None else "All rows"
        groups[key]  # retain groups whose measure is entirely invalid
        if operation == "count":
            groups[key].append(1)
        else:
            try:
                value = Decimal(str(row[mi]).strip())
                if (
                    not value.is_finite()
                    or abs(value.adjusted()) > 308
                    or len(value.as_tuple().digits) > 38
                ):
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                skipped += 1
                continue
            groups[key].append(value)

    def calc(values):
        if operation == "count":
            return len(values)
        if not values:
            return None
        with localcontext() as ctx:
            ctx.prec = 700  # exact sums across the supported decimal exponent range
            if operation == "sum":
                return sum(values, Decimal(0))
            if operation == "average":
                total = sum(values, Decimal(0))
                ctx.prec = 38
                return total / len(values)
            return min(values) if operation == "min" else max(values)

    total = calc([v for values in groups.values() for v in values])
    result = [(key, calc(values)) for key, values in groups.items()]
    result.sort(
        key=lambda item: (item[1] is not None, item[1] if item[1] is not None else 0), reverse=True
    )
    return matched, skipped, total, result
