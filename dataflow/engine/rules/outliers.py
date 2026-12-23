"""Phase 12: advisory IQR and population Z-score flags; never remove rows."""

from decimal import Decimal, localcontext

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


def _quantile(sorted_values, fraction):
    """Linear interpolation at (n - 1) * fraction, the usual inclusive quartile."""
    position = Decimal(len(sorted_values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (position - lower)


def apply(dataset, params, step_id="outliers"):
    check_params(params, ("column", "method", "threshold"))
    column = params.get("column")
    index = column_index(dataset, column)
    method = choice(params, "method", ("iqr", "zscore"), "iqr")
    threshold = number(params.get("threshold", "1.5" if method == "iqr" else "3"))
    if threshold <= 0:
        raise RuleError("Outlier threshold must be greater than zero.")
    observations = []
    skipped = 0
    for row in dataset.rows:
        if missing(row.values[index]):
            skipped += 1
            continue
        try:
            observations.append((row, number(row.values[index])))
        except RuleError:
            skipped += 1
    skipped_note = f"Missing or nonnumeric values not evaluated: {skipped}"
    minimum_count = 4 if method == "iqr" else 2
    if len(observations) < minimum_count:
        return RuleResult(dataset, notes=(skipped_note, f"Need at least {minimum_count} numeric values."))

    review = []
    with localcontext() as context:
        context.prec = 50
        values = sorted(value for _, value in observations)
        if method == "iqr":
            q1 = _quantile(values, Decimal("0.25"))
            q3 = _quantile(values, Decimal("0.75"))
            iqr = q3 - q1
            lower, upper = q1 - threshold * iqr, q3 + threshold * iqr
            for row, value in observations:
                if value < lower or value > upper:
                    review.append(event(dataset, row, step_id, "Value is outside IQR bounds.",
                                        excluded=False, column=column, code="outlier"))
            notes = (skipped_note, f"IQR bounds: {lower} to {upper}")
        else:
            mean = sum(values) / len(values)
            deviation = (sum((value - mean) ** 2 for value in values) / len(values)).sqrt()
            if not deviation:
                return RuleResult(dataset, notes=(skipped_note, "Zero standard deviation; no Z-score flags."))
            for row, value in observations:
                z = (value - mean) / deviation
                if abs(z) > threshold:
                    review.append(event(dataset, row, step_id, f"Absolute Z-score exceeds {threshold}.",
                                        excluded=False, column=column, code="outlier"))
            notes = (skipped_note, f"Population mean: {mean}; standard deviation: {deviation}")
    return RuleResult(dataset, tuple(review), notes)
