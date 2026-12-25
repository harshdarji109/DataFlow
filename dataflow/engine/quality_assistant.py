"""Explainable quality scores and editable, opt-in rule suggestions."""

from dataclasses import dataclass
from math import isfinite
from uuid import uuid4

from dataflow.engine.profiling import profile_records


@dataclass(frozen=True)
class Component:
    name: str
    passed: int
    total: int
    weight: float

    @property
    def percent(self):
        return 100 * self.passed / self.total if self.total else None


def quality_score(profile, weights=(1, 1, 1)):
    if len(weights) != 3 or any(not isfinite(w) or w < 0 for w in weights) or not any(weights):
        raise ValueError("Set three nonnegative weights with at least one positive value.")
    cells = profile.row_count * profile.column_count
    missing = sum(c.missing for c in profile.columns)
    invalid = sum(c.invalid for c in profile.columns)
    components = [
        Component("Completeness", cells - missing, cells, weights[0]),
        Component("Type validity", cells - missing - invalid, cells - missing, weights[1]),
        Component(
            "Exact-row uniqueness",
            profile.row_count - profile.duplicate_rows,
            profile.row_count,
            weights[2],
        ),
    ]
    usable = [c for c in components if c.total and c.weight]
    score = (
        sum(c.percent * c.weight for c in usable) / sum(c.weight for c in usable)
        if usable
        else None
    )
    return {
        "score": score,
        "rows": profile.row_count,
        "columns": profile.column_count,
        "components": [
            {
                "name": c.name,
                "passed": c.passed,
                "total": c.total,
                "weight": c.weight,
                "percent": c.percent,
            }
            for c in components
        ],
    }


def compare_quality(before, after, overrides=None):
    original = profile_records(before.columns, (r.values for r in before.rows), overrides)
    expected = {
        c.name: {"type": c.selected_type, **((overrides or {}).get(c.name, {}))}
        for c in original.columns
    }
    cleaned = profile_records(
        after.columns,
        (r.values for r in after.rows),
        {k: v for k, v in expected.items() if k in after.columns},
    )
    return {"before": quality_score(original), "after": quality_score(cleaned)}


@dataclass(frozen=True)
class Suggestion:
    title: str
    explanation: str
    operation: str
    params: dict

    def step(self):
        from dataflow.engine.pipeline import Step

        return Step(uuid4().hex[:12], self.operation, self.params)


def suggestions(profile, overrides=None):
    proposed = []
    if profile.duplicate_rows:
        proposed.append(
            Suggestion(
                "Exact duplicates",
                f"{profile.duplicate_rows} repeated rows. Review before excluding repeats.",
                "duplicates",
                {},
            )
        )
    for column in profile.columns:
        name = column.name
        if column.missing:
            proposed.append(
                Suggestion(
                    f"{name}: missing values",
                    f"{column.missing} blank cells. Flag required fields; edit the policy if appropriate.",
                    "validation",
                    {"column": name, "check": "required", "on_failure": "flag"},
                )
            )
        if column.invalid and column.selected_type != "Text":
            proposed.append(
                Suggestion(
                    f"{name}: type validation",
                    f"{column.invalid} invalid values; flag for review.",
                    "validation",
                    {
                        "column": name,
                        "check": "type",
                        "type": column.selected_type,
                        "date_format": (overrides or {}).get(name, {}).get("date_format", ""),
                        "on_failure": "flag",
                    },
                )
            )
        if column.spelling_groups:
            mapping = {}
            for example in column.examples:
                if example.reason == "Case/space variant":
                    mapping.setdefault(example.value.strip().casefold(), example.value.strip())
            if mapping:
                proposed.append(
                    Suggestion(
                        f"{name}: text variants",
                        f"{column.spelling_groups} case/space groups; review the example mappings.",
                        "transformation",
                        {"mode": "text", "columns": [name], "operation": "map", "mapping": mapping},
                    )
                )
        key = name.casefold().strip()
        if key in {"email", "email address", "e-mail"}:
            proposed.append(
                Suggestion(
                    f"{name}: email format",
                    "Optional business rule: flag malformed email addresses.",
                    "validation",
                    {
                        "column": name,
                        "check": "regex",
                        "pattern": r"[^@\s]+@[^@\s]+\.[^@\s]+",
                        "on_failure": "flag",
                    },
                )
            )
        elif key in {"quantity", "units", "unit price", "price", "discount %"}:
            params = {
                "column": name,
                "check": "range",
                "min": "1" if key in {"quantity", "units"} else "0",
                "on_failure": "flag",
            }
            if key == "discount %":
                params["max"] = "100"
            proposed.append(
                Suggestion(
                    f"{name}: numeric range",
                    "Optional business convention; review the bounds before use.",
                    "validation",
                    params,
                )
            )
    return tuple(proposed)
