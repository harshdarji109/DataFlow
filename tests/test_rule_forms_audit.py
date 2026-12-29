"""End-to-end audit of no-code rule forms and their actual pipeline output."""

from datetime import date
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QDialogButtonBox

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import run_pipeline
from dataflow.ui.step_dialog import SPECS, StepDialog


def configure(dialog, kind, params):
    dialog.kind.setCurrentText(kind)
    for key, value in params.items():
        widget_kind, widget = dialog.widgets[key]
        if widget_kind in ("choice", "column", "optional_column"):
            widget.setCurrentText(str(value))
        elif widget_kind == "multi":
            for i in range(widget.count()):
                item = widget.item(i)
                item.setSelected(item.text() in value)
        elif widget_kind == "bool":
            widget.setChecked(value)
        elif widget_kind in ("lines", "map"):
            widget.setPlainText(value)
        else:
            widget.setText(str(value))


def accept(dialog):
    button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
    button.click()
    assert dialog.result_step is not None, dialog.notice.text()
    return dialog.result_step


# Independent expected values for each form and available rule modes.
CASES = [
    (
        "Duplicates",
        {"columns": ["A"], "key_conflicts": "flag"},
        ("A",),
        [("x",), ("x",), ("y",)],
        [("x",), ("y",)],
        0,
    ),
    (
        "Missing values",
        {"columns": ["A"], "action": "keep"},
        ("A",),
        [("1",), ("",), ("3",)],
        [("1",), ("",), ("3",)],
        0,
    ),
    (
        "Missing values",
        {"columns": ["A"], "action": "replace", "value": "0"},
        ("A",),
        [("1",), ("",), ("3",)],
        [("1",), ("0",), ("3",)],
        0,
    ),
    (
        "Missing values",
        {"columns": ["A"], "action": "exclude"},
        ("A",),
        [("1",), ("",), ("3",)],
        [("1",), ("3",)],
        0,
    ),
    (
        "Missing values",
        {"columns": ["A"], "action": "median"},
        ("A",),
        [("1",), ("",), ("3",)],
        [("1",), (Decimal(2),), ("3",)],
        0,
    ),
    (
        "Missing values",
        {"columns": ["A"], "action": "mode"},
        ("A",),
        [("x",), ("x",), ("",), ("y",)],
        [("x",), ("x",), ("x",), ("y",)],
        0,
    ),
    ("Required field", {"column": "A"}, ("A",), [("x",), ("",), ("0",)], [("x",), ("0",)], 0),
    (
        "Expected type",
        {"column": "A", "type": "Integer"},
        ("A",),
        [("2",), ("2.5",), ("bad",)],
        [("2",)],
        0,
    ),
    (
        "Numeric range",
        {"column": "A", "min": "1", "max": "3"},
        ("A",),
        [("1",), ("3",), ("4",), ("bad",)],
        [("1",), ("3",)],
        0,
    ),
    (
        "Date validation",
        {"column": "A", "date_format": "%Y-%m-%d"},
        ("A",),
        [("2026-01-01",), ("2026-02-30",)],
        [("2026-01-01",)],
        0,
    ),
    (
        "Pattern validation",
        {"column": "A", "pattern": r"[A-Z]{2}[0-9]", "on_failure": "flag"},
        ("A",),
        [("AB1",), ("a",)],
        [("AB1",), ("a",)],
        1,
    ),
    (
        "Allowed values",
        {"column": "A", "values": "Open\nClosed"},
        ("A",),
        [("Open",), ("Other",), ("Closed",)],
        [("Open",), ("Closed",)],
        0,
    ),
    (
        "Compare columns",
        {"column": "A", "other_column": "B", "comparison": "gte", "comparison_type": "Number"},
        ("A", "B"),
        [("3", "2"), ("1", "2")],
        [("3", "2")],
        0,
    ),
    (
        "Compare columns",
        {
            "column": "A",
            "other_column": "B",
            "comparison": "lt",
            "comparison_type": "Date",
            "date_format": "%Y-%m-%d",
        },
        ("A", "B"),
        [("2026-01-01", "2026-01-02"), ("2026-01-02", "2026-01-01")],
        [("2026-01-01", "2026-01-02")],
        0,
    ),
    (
        "Compare columns",
        {"column": "A", "other_column": "B", "comparison": "eq", "comparison_type": "Text"},
        ("A", "B"),
        [("x", "x"), ("x", "y")],
        [("x", "x")],
        0,
    ),
    (
        "Validate product",
        {"column": "C", "left": "A", "right": "B", "tolerance": "0.01"},
        ("A", "B", "C"),
        [("2", "3", "6.01"), ("2", "3", "7")],
        [("2", "3", "6.01")],
        0,
    ),
    ("Rename columns", {"mapping": "A=New A"}, ("A",), [("x",)], [("x",)], 0),
    ("Convert type", {"column": "A", "type": "Integer"}, ("A",), [("2",), ("bad",)], [(2,)], 0),
    (
        "Convert type",
        {"column": "A", "type": "Decimal"},
        ("A",),
        [("2.50",), ("bad",)],
        [(Decimal("2.50"),)],
        0,
    ),
    (
        "Convert type",
        {"column": "A", "type": "Date", "date_format": "%Y-%m-%d"},
        ("A",),
        [("2026-01-01",), ("bad",)],
        [(date(2026, 1, 1),)],
        0,
    ),
    ("Convert type", {"column": "A", "type": "Text"}, ("A",), [(2,), ("x",)], [("2",), ("x",)], 0),
    (
        "Outlier detection",
        {"column": "A", "method": "iqr"},
        ("A",),
        [("1",), ("1",), ("1",), ("1",), ("100",)],
        [("1",), ("1",), ("1",), ("1",), ("100",)],
        1,
    ),
    (
        "Outlier detection",
        {"column": "A", "method": "zscore", "threshold": "1.5"},
        ("A",),
        [("1",), ("1",), ("1",), ("1",), ("100",)],
        [("1",), ("1",), ("1",), ("1",), ("100",)],
        1,
    ),
]
for operation, expected in [
    ("trim", "mOuSe"),
    ("lower", " mouse "),
    ("upper", " MOUSE "),
    ("title", " Mouse "),
    ("map", "Mouse"),
]:
    CASES.append(
        (
            "Text standardization",
            {"columns": ["A"], "operation": operation, "mapping": "mouse=Mouse"},
            ("A",),
            [(" mOuSe ",)],
            [(expected,)],
            0,
        )
    )

for operator, value, expected in [
    ("equals", "2", [("2",)]),
    ("not_equals", "2", [("1",), ("3",), ("",)]),
    ("contains", "2", [("2",)]),
    ("gt", "2", [("3",)]),
    ("gte", "2", [("2",), ("3",)]),
    ("lt", "2", [("1",)]),
    ("lte", "2", [("1",), ("2",)]),
    ("missing", "", [("",)]),
    ("not_missing", "", [("1",), ("2",), ("3",)]),
]:
    CASES.append(
        (
            "Filter rows",
            {"column": "A", "operator": operator, "value": value},
            ("A",),
            [("1",), ("2",), ("3",), ("",)],
            expected,
            0,
        )
    )

for operator, expected in [
    ("add", Decimal(8)),
    ("subtract", Decimal(4)),
    ("multiply", Decimal(12)),
    ("divide", Decimal(3)),
]:
    CASES.append(
        (
            "Derived column",
            {"new_column": "Result", "left": "A", "right": "B", "operator": operator},
            ("A", "B"),
            [("6", "2")],
            [("6", "2", expected)],
            0,
        )
    )
CASES.append(
    (
        "Derived column",
        {
            "new_column": "Result",
            "left": "A",
            "constant": "2",
            "operator": "multiply",
            "type": "Integer",
        },
        ("A",),
        [("6",)],
        [("6", 12)],
        0,
    )
)


@pytest.mark.parametrize(
    "kind,params,columns,rows,expected,flagged",
    CASES,
    ids=[f"{i}-{case[0]}" for i, case in enumerate(CASES)],
)
def test_rule_form_run_and_reopen(qtbot, kind, params, columns, rows, expected, flagged):
    dialog = StepDialog(columns)
    qtbot.addWidget(dialog)
    configure(dialog, kind, params)
    step = accept(dialog)
    result = run_pipeline(Dataset.from_rows(columns, rows), [step], track_changes=True)
    assert [r.values for r in result.clean.rows] == expected
    assert result.flagged_count == flagged
    assert result.input_count == result.accepted_count + result.excluded_count
    if kind == "Rename columns":
        assert result.clean.columns == ("New A",)
    if kind == "Derived column":
        assert result.clean.columns[-1] == "Result"
    reopened = StepDialog(columns, step)
    qtbot.addWidget(reopened)
    assert reopened.kind.currentText() == kind
    assert accept(reopened).params == step.params


def test_form_inventory_and_cancel(qtbot):
    assert {case[0] for case in CASES} == set(SPECS)
    dialog = StepDialog(("A",))
    qtbot.addWidget(dialog)
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
    assert dialog.result_step is None
