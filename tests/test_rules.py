"""Independent acceptance checks for Stage C phases 8–12."""

from datetime import date
from decimal import Decimal

import pytest

from dataflow.engine.dataset import Dataset
from dataflow.engine.rules import duplicates, missing_values, outliers, transformation, validation
from dataflow.engine.rules.common import RuleError


def table(columns, rows):
    return Dataset.from_rows(columns, rows)


def test_duplicates_preserve_first_and_original_values():
    data = table(("id", "value"), [("001", "X"), ("001", "X"), ("002", "X")])
    result = duplicates.apply(data, {})
    assert [r.source_row for r in result.dataset.rows] == [1, 3]
    assert result.review[0].source_row == 2 and result.review[0].related_row == 1
    assert result.review[0].original == {"id": "001", "value": "X"}
    assert result.review[0].excluded and result.review[0].code == "duplicate"
    assert len(data.rows) == 3


def test_key_conflicts_distinguished_from_exact_repeats():
    data = table(("id", "value"), [("1", "A"), ("1", "B"), ("1", "B")])
    result = duplicates.apply(data, {"columns": ["id"]})
    assert [r.source_row for r in result.dataset.rows] == [1, 2]
    assert [e.code for e in result.review] == ["key_conflict", "duplicate"]
    assert not result.review[0].excluded and result.review[1].related_row == 2
    excluded = duplicates.apply(data, {"columns": ["id"], "key_conflicts": "exclude"})
    assert len(excluded.dataset.rows) == 1


@pytest.mark.parametrize("action,expected", [("keep", 4), ("replace", 4), ("exclude", 2)])
def test_missing_value_actions_zero_is_not_missing(action, expected):
    data = table(("id", "amount"), [("001", ""), ("002", "  "), ("003", "0"), ("004", 0)])
    result = missing_values.apply(data, {"columns": ["amount"], "action": action, "value": "Unknown"})
    assert len(result.dataset.rows) == expected
    if action == "replace":
        assert result.dataset.rows[0].values == ("001", "Unknown")
        assert result.dataset.rows[0].original == ("001", "")
        assert result.dataset.rows[2].values[1] == "0"
    if action == "exclude":
        assert [e.source_row for e in result.review] == [1, 2]
    assert data.rows[0].values[1] == ""


@pytest.mark.parametrize("params,expected", [
    ({"check": "required"}, [1, 2, 3, 4, 5]),
    ({"check": "type", "type": "Integer"}, [1, 2, 6]),
    ({"check": "range", "min": "1", "max": "10", "required": True}, [1, 4]),
    ({"check": "regex", "pattern": r"[0-9]{3}"}, [1, 6]),
    ({"check": "allowed", "values": ["001", "abc"]}, [1, 3, 6]),
])
def test_validation_rules(params, expected):
    data = table(("value",), [("001",), ("-1",), ("abc",), ("1.5",), ("2026-12-01",), ("",)])
    result = validation.apply(data, {"column": "value", **params})
    assert [r.source_row for r in result.dataset.rows] == expected
    assert len(result.review) == len(data.rows) - len(expected)


def test_date_ambiguity_and_flag_policy():
    data = table(("when",), [("01/02/2026",), ("15/02/2026",), ("bad",)])
    result = validation.apply(data, {"column": "when", "check": "date", "on_failure": "flag"})
    assert len(result.dataset.rows) == 3
    assert [e.source_row for e in result.review] == [1, 3]
    assert all(not e.excluded for e in result.review)
    explicit = validation.apply(data, {"column": "when", "check": "date", "date_format": "%d/%m/%Y"})
    assert [r.source_row for r in explicit.dataset.rows] == [1, 2]


def test_transformation_text_rename_derive_and_filter():
    data = table(("product", "qty", "price"), [(" MOUSE ", "2", "12.34"), ("USB Cable", "-1", "10")])
    standardized = transformation.apply(data, {"mode": "text", "columns": ["product"], "operation": "map",
                                               "mapping": {"mouse": "Mouse"}}).dataset
    assert standardized.rows[0].values[0] == "Mouse"
    assert standardized.rows[1].values[0] == "USB Cable"
    renamed = transformation.apply(standardized, {"mode": "rename", "mapping": {"qty": "units"}}).dataset
    filtered = transformation.apply(renamed, {"mode": "filter", "column": "units", "operator": "gt", "value": "0"})
    assert filtered.review[0].code == "filtered"
    assert filtered.review[0].original["qty"] == "-1"
    result = transformation.apply(filtered.dataset, {"mode": "derive", "new_column": "paise", "left": "units",
                                                      "right": "price", "operator": "multiply", "factor": "100", "type": "Integer"})
    assert result.dataset.records() == [{"product": "Mouse", "units": "2", "price": "12.34", "paise": 2468}]
    assert result.dataset.rows[0].original == (" MOUSE ", "2", "12.34")


def test_derive_and_cast_bad_values_reviewed_not_crashes():
    data = table(("id", "amount", "when"), [("001", "2.50", "2026-12-01"), ("002", "bad", "bad")])
    result = transformation.apply(data, {"mode": "cast", "column": "amount", "type": "Decimal"})
    assert result.dataset.rows[0].values[1] == Decimal("2.50")
    assert result.review[0].source_row == 2
    dated = transformation.apply(result.dataset, {"mode": "cast", "column": "when", "type": "Date"})
    assert dated.dataset.rows[0].values[2] == date(2026, 12, 1)
    zero = transformation.apply(dated.dataset, {"mode": "derive", "new_column": "x", "left": "amount",
                                                "constant": 0, "operator": "divide"})
    assert not zero.dataset.rows and zero.review[0].code == "derive_error"


@pytest.mark.parametrize("method,params", [("iqr", {}), ("zscore", {"threshold": "3"})])
def test_outliers_are_flagged_not_removed(method, params):
    data = table(("amount",), [("10",)] * 20 + [("1000",), ("",), ("bad",)])
    result = outliers.apply(data, {"column": "amount", "method": method, **params})
    assert result.dataset is data
    assert [e.source_row for e in result.review] == [21]
    assert not result.review[0].excluded and result.review[0].code == "outlier"
    assert "2" in result.notes[0]


def test_outlier_small_sample_and_zero_deviation():
    data = table(("x",), [("2",), ("2",)])
    assert not outliers.apply(data, {"column": "x", "method": "iqr"}).review
    assert not outliers.apply(data, {"column": "x", "method": "zscore"}).review


@pytest.mark.parametrize("rule,params", [
    (duplicates, {"columns": ["missing"]}),
    (missing_values, {"action": "replace", "value": " "}),
    (validation, {"column": "x", "check": "range", "min": 2, "max": 1}),
    (validation, {"column": "x", "check": "regex", "pattern": "["}),
    (transformation, {"mode": "rename", "mapping": {"x": "y"}}),
    (transformation, {"mode": "derive", "new_column": "x", "left": "x", "constant": 2, "operator": "multiply"}),
    (outliers, {"column": "x", "threshold": "0"}),
])
def test_invalid_rule_configuration_fails_on_empty_input(rule, params):
    with pytest.raises(RuleError):
        rule.apply(table(("x", "y"), []), params)
