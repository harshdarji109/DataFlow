"""No-code parameter form for every Stage C rule family."""

from uuid import uuid4

from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QVBoxLayout,
)

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import Step, validate_pipeline
from dataflow.engine.profiling import DATE_FORMATS, TYPES
from dataflow.ui.pages import label

# Field: key, label, input type, choices/default. Rule settings are compiled, never evaluated as code.
SPECS = {
    "Duplicates": (
        "duplicates",
        {},
        [
            ("columns", "Compare columns", "multi", None),
            ("key_conflicts", "Conflicting keys", "choice", ("flag", "exclude")),
        ],
    ),
    "Missing values": (
        "missing_values",
        {},
        [
            ("columns", "Selected columns", "multi", None),
            ("action", "Action", "choice", ("keep", "replace", "exclude", "median", "mode")),
            ("value", "Replacement", "optional", ""),
        ],
    ),
    "Required field": ("validation", {"check": "required"}, []),
    "Expected type": (
        "validation",
        {"check": "type"},
        [
            ("type", "Type", "choice", TYPES),
            ("date_format", "Date format", "choice", ("", *DATE_FORMATS)),
        ],
    ),
    "Numeric range": (
        "validation",
        {"check": "range"},
        [
            ("min", "Minimum (inclusive)", "optional", ""),
            ("max", "Maximum (inclusive)", "optional", ""),
        ],
    ),
    "Date validation": (
        "validation",
        {"check": "date"},
        [("date_format", "Date format", "choice", ("", *DATE_FORMATS))],
    ),
    "Pattern validation": (
        "validation",
        {"check": "regex"},
        [("pattern", "Full-match pattern", "text", "")],
    ),
    "Allowed values": (
        "validation",
        {"check": "allowed"},
        [("values", "Allowed values (one per line)", "lines", "")],
    ),
    "Compare columns": ("validation", {"check": "compare"}, [
        ("other_column", "Other column", "column", None),
        ("comparison", "Comparison", "choice", ("eq", "lt", "lte", "gt", "gte")),
        ("comparison_type", "Compare as", "choice", ("Number", "Date", "Text")),
        ("date_format", "Date format", "choice", ("", *DATE_FORMATS)),
    ]),
    "Validate product": ("validation", {"check": "product"}, [
        ("left", "Left operand", "column", None),
        ("right", "Right operand", "column", None),
        ("tolerance", "Absolute tolerance", "text", "0"),
    ]),
    "Text standardization": (
        "transformation",
        {"mode": "text"},
        [
            ("columns", "Selected columns", "multi", None),
            ("operation", "Operation", "choice", ("trim", "lower", "upper", "title", "map")),
            ("mapping", "Spelling map (old=new per line)", "map", ""),
        ],
    ),
    "Rename columns": (
        "transformation",
        {"mode": "rename"},
        [("mapping", "Rename map (old=new per line)", "map", "")],
    ),
    "Filter rows": (
        "transformation",
        {"mode": "filter"},
        [
            ("column", "Column", "column", None),
            (
                "operator",
                "Retain when",
                "choice",
                (
                    "equals",
                    "not_equals",
                    "contains",
                    "gt",
                    "gte",
                    "lt",
                    "lte",
                    "missing",
                    "not_missing",
                ),
            ),
            ("value", "Comparison value", "text", ""),
        ],
    ),
    "Derived column": (
        "transformation",
        {"mode": "derive"},
        [
            ("new_column", "New column", "text", ""),
            ("left", "Left column", "column", None),
            ("operator", "Operation", "choice", ("add", "subtract", "multiply", "divide")),
            ("right", "Right column (or constant below)", "optional_column", None),
            ("constant", "Right numeric constant", "optional", ""),
            ("factor", "Multiplier", "text", "1"),
            ("type", "Output type", "choice", ("Decimal", "Integer")),
        ],
    ),
    "Convert type": (
        "transformation",
        {"mode": "cast"},
        [
            ("column", "Column", "column", None),
            ("type", "Type", "choice", TYPES),
            ("date_format", "Date format", "choice", ("", *DATE_FORMATS)),
        ],
    ),
    "Outlier detection": (
        "outliers",
        {},
        [
            ("column", "Numeric column", "column", None),
            ("method", "Method", "choice", ("iqr", "zscore")),
            ("threshold", "Threshold (blank = default)", "optional", ""),
        ],
    ),
}


class StepDialog(QDialog):
    def __init__(self, columns, step=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit step" if step else "Add processing step")
        self.setMinimumWidth(520)
        self.columns = tuple(columns)
        self.step = step
        self.result_step = None
        self.widgets = {}
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(20, 20, 20, 20)
        self.layout.setSpacing(12)
        self.layout.addWidget(label(self.windowTitle(), "sectionHeading"))
        self.kind = QComboBox()
        self.kind.setAccessibleName("Rule type")
        self.kind.addItems(SPECS)
        self.layout.addWidget(self.kind)
        self.form = QFormLayout()
        self.layout.addLayout(self.form)
        self.notice = label("", "cardText", True)
        self.layout.addWidget(self.notice)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        self.layout.addWidget(buttons)
        if step:
            for name, (operation, fixed, _) in SPECS.items():
                if operation == step.operation and all(
                    step.params.get(k) == v for k, v in fixed.items()
                ):
                    self.kind.setCurrentText(name)
                    break
        self.kind.currentTextChanged.connect(lambda _: self._build({}))
        self._build(step.params if step else {})

    def _build(self, settings):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.widgets.clear()
        operation, _, fields = SPECS[self.kind.currentText()]
        if operation == "validation":
            fields = [
                ("column", "Column", "column", None),
                *fields,
                ("required", "Reject blank values", "bool", False),
                ("on_failure", "On failure", "choice", ("exclude", "flag")),
            ]
        for key, title, kind, option in fields:
            value = settings.get(key)
            if kind in ("choice", "column", "optional_column"):
                widget = QComboBox()
                choices = (
                    option
                    if kind == "choice"
                    else (("", *self.columns) if kind == "optional_column" else self.columns)
                )
                widget.addItems(choices)
                if value is not None:
                    widget.setCurrentText(str(value))
            elif kind == "multi":
                widget = QListWidget()
                widget.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
                widget.setMaximumHeight(120)
                widget.addItems(self.columns)
                for i in range(widget.count()):
                    widget.item(i).setSelected(value is None or widget.item(i).text() in value)
            elif kind in ("map", "lines"):
                widget = QPlainTextEdit()
                widget.setMaximumHeight(105)
                if kind == "map" and isinstance(value, dict):
                    widget.setPlainText("\n".join(f"{k}={v}" for k, v in value.items()))
                elif kind == "lines" and value:
                    widget.setPlainText("\n".join(value))
            elif kind == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(value))
            else:
                widget = QLineEdit(str(value if value is not None else option or ""))
            widget.setObjectName("rule_" + key)
            self.form.addRow(title, widget)
            self.widgets[key] = (kind, widget)

    def _accept(self):
        operation, fixed, _ = SPECS[self.kind.currentText()]
        params = dict(fixed)
        try:
            for key, (kind, widget) in self.widgets.items():
                if kind in ("choice", "column", "optional_column"):
                    value = widget.currentText()
                    if kind == "optional_column" and not value:
                        continue
                elif kind == "multi":
                    value = [item.text() for item in widget.selectedItems()]
                elif kind == "bool":
                    value = widget.isChecked()
                elif kind in ("map", "lines"):
                    lines = [v for v in widget.toPlainText().splitlines() if v.strip()]
                    if kind == "map":
                        value = {}
                        for line in lines:
                            old, sep, new = line.partition("=")
                            if not sep or old.strip() in value:
                                raise ValueError("Use unique old=new mapping lines.")
                            value[old.strip()] = new.strip()
                    else:
                        value = lines
                else:
                    value = widget.text()
                    if kind == "optional" and not value.strip():
                        continue
                params[key] = value
            if params.get("mode") == "derive" and params.get("right") and "constant" in params:
                raise ValueError("Select either a right column or a constant, not both.")
            step = Step(
                self.step.step_id if self.step else uuid4().hex[:12],
                operation,
                params,
                (),
                self.step.enabled if self.step else True,
            )
            validate_pipeline(Dataset.from_rows(self.columns, []), [step])
        except (ValueError, TypeError) as exc:
            self.notice.setText(str(exc))
            return
        self.result_step = step
        self.accept()
