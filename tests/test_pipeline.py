"""Phase 13 integration: dependency preflight, lineage, replay and two real domains."""

import json
from collections import defaultdict
from pathlib import Path

import pytest

from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.demo import attendance_steps, sales_steps
from dataflow.engine.pipeline import (
    PipelineCancelled,
    PipelineError,
    Step,
    order_steps,
    run_pipeline,
    run_source,
    validate_pipeline,
)
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.sources import SourceStore

SAMPLES = Path(__file__).parents[1] / "samples"


def test_specification_sales_acceptance_and_replay():
    path = SAMPLES / "sales.csv"
    original = path.read_bytes()
    data = load_dataset(path)
    logs = []
    result = run_pipeline(data, sales_steps(), on_step=logs.append)
    assert (result.input_count, result.accepted_count, result.excluded_count) == (6, 4, 2)
    assert [r.source_row for r in result.clean.rows] == [1, 3, 4, 6]
    assert [(e.source_row, e.code) for e in result.review] == [(2, "duplicate"), (5, "invalid")]
    assert result.review[0].related_row == 1 and result.review[1].original["Quantity"] == "-1"
    totals = defaultdict(int)
    units = 0
    for row in result.clean.records():
        totals[row["Product"]] += row["Revenue paise"]
        units += int(row["Quantity"])
    assert dict(totals) == {"Mouse": 250000, "Keyboard": 120000, "USB Cable": 60000}
    assert units == 10 and sum(totals.values()) == 430000
    assert sum(log.excluded for log in logs) == result.excluded_count
    assert tuple(logs) == result.step_logs
    assert len(result.outcomes) == 6 and sum(o.status == "excluded" for o in result.outcomes) == 2
    serialized = json.dumps([step.to_dict() for step in sales_steps()])
    replay = run_pipeline(data, json.loads(serialized))
    assert replay.clean == result.clean and replay.review == result.review and replay.outcomes == result.outcomes
    assert path.read_bytes() == original and len(data.rows) == 6


@pytest.mark.parametrize("filename,options", [("attendance.csv", ReadOptions()),
                                             ("attendance.xlsx", ReadOptions(sheet="Attendance"))])
def test_second_domain_csv_and_excel(filename, options):
    path = SAMPLES / filename
    original = path.read_bytes()
    result = run_pipeline(load_dataset(path, options), attendance_steps())
    assert (result.input_count, result.accepted_count, result.excluded_count) == (5, 3, 2)
    assert [row["Student ID"] for row in result.clean.records()] == ["001", "002", "001"]
    assert [row["Status"] for row in result.clean.records()] == ["Present", "Absent", "Present"]
    assert [(e.source_row, e.code) for e in result.review] == [(4, "missing"), (5, "invalid")]
    assert path.read_bytes() == original


def test_dependency_order_and_disabled_step():
    dataset = Dataset.from_rows(("old", "price"), [("2", "3")])
    steps = [
        Step("calc", "transformation", {"mode": "derive", "new_column": "total", "left": "units",
             "right": "price", "operator": "multiply", "type": "Integer"}, ("rename",)),
        Step("disabled", "validation", {"column": "not-present", "check": "required"}, enabled=False),
        Step("rename", "transformation", {"mode": "rename", "mapping": {"old": "units"}}),
    ]
    ordered, schema = validate_pipeline(dataset, steps)
    assert [s.step_id for s in ordered] == ["disabled", "rename", "calc"]
    assert schema == ("units", "price", "total")
    result = run_pipeline(dataset, steps)
    assert result.clean.records()[0]["total"] == 6
    assert result.step_logs[0].status == "disabled"


@pytest.mark.parametrize("steps,match", [
    ([Step("a", "duplicates", depends_on=("b",)), Step("b", "duplicates", depends_on=("a",))], "Circular"),
    ([Step("a", "duplicates", depends_on=("a",))], "Circular"),
    ([Step("a", "duplicates", depends_on=("gone",))], "missing step"),
    ([Step("a", "duplicates"), Step("a", "duplicates")], "Duplicate step ID"),
    ([Step("a", "unknown")], "unknown operation"),
    ([Step("a", "duplicates", depends_on=None)], "depends_on"),
    ([{"step_id": "a", "operation": "duplicates", "enabled": "false"}], "invalid enabled"),
])
def test_reject_invalid_graph(steps, match):
    with pytest.raises(PipelineError, match=match):
        order_steps(steps)


def test_preflight_rejects_missing_column_before_running_any_step():
    dataset = Dataset.from_rows(("x",), [("1",), ("1",)])
    steps = [Step("dup", "duplicates"), Step("bad", "validation", {"column": "gone", "check": "required"})]
    logs = []
    with pytest.raises(PipelineError, match="Step 'bad'.*gone"):
        run_pipeline(dataset, steps, on_step=logs.append)
    assert not logs and len(dataset.rows) == 2


def test_flagged_then_excluded_has_one_final_outcome():
    dataset = Dataset.from_rows(("x",), [("1",), ("1",), ("1",), ("100",), ("1",)])
    steps = [Step("outlier", "outliers", {"column": "x"}),
             Step("range", "validation", {"column": "x", "check": "range", "max": 10})]
    result = run_pipeline(dataset, steps)
    assert result.input_count == 5 and result.accepted_count == 4 and result.excluded_count == 1
    assert result.flagged_count == 1
    outcome = result.outcomes[3]
    assert outcome.status == "excluded" and outcome.flagged and outcome.excluded_step == "range"
    assert [e.excluded for e in result.review] == [False, True]


def test_cooperative_cancel_between_steps_no_result_or_input_changes():
    dataset = Dataset.from_rows(("x",), [("1",), ("1",)])
    steps = [Step("one", "duplicates"), Step("two", "duplicates")]
    logs = []
    with pytest.raises(PipelineCancelled):
        run_pipeline(dataset, steps, on_step=logs.append, is_cancelled=lambda: bool(logs))
    assert len(logs) == 1 and len(dataset.rows) == 2


def test_run_saved_source_rejects_changed_file_and_keeps_previous_result(tmp_path):
    path = tmp_path / "sales.csv"
    path.write_bytes((SAMPLES / "sales.csv").read_bytes())
    store = ProjectStore(tmp_path / "catalog.sqlite")
    project = store.create_project("Sales", "", tmp_path / "workspaces")
    options = ReadOptions()
    source = SourceStore(project).save(path, options, fingerprint(path), load_dataset(path).columns)
    result = run_source(source, sales_steps())
    assert result.accepted_count == 4
    path.write_text("wrong,columns\n1,2\n", encoding="utf-8")
    with pytest.raises(ReaderError, match="changed"):
        run_source(source, sales_steps())
    assert result.accepted_count == 4 and result.clean.records()[0]["Revenue paise"] == 100000


def test_empty_data_and_no_steps_are_safe():
    table = Dataset.from_rows(("x",), [])
    result = run_pipeline(table, [Step("deduplicate", "duplicates")])
    assert result.input_count == result.accepted_count == result.excluded_count == 0
    table = Dataset.from_rows(("x",), [("001",)])
    result = run_pipeline(table, [])
    assert result.clean is table and result.accepted_count == 1
