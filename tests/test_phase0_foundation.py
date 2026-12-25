"""Feature development baseline and compatibility contract for the v0.27.0 release."""

import pytest

from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.joins import join_datasets
from dataflow.engine.pipeline import PipelineError, validate_pipeline
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import recover_project
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore


def test_bulk_import_and_schema_fixtures(phase0_sales_workbooks):
    options = ReadOptions(sheet="Sales")
    fingerprints = {name: fingerprint(path) for name, path in phase0_sales_workbooks.items()}
    datasets = {
        name: load_dataset(path, options) for name, path in phase0_sales_workbooks.items()
    }
    jan, feb, mar = (datasets[month] for month in ("jan", "feb", "mar"))
    assert [len(dataset.rows) for dataset in (jan, feb, mar)] == [100, 100, 100]
    assert set(feb.columns) == set(jan.columns) and feb.columns != jan.columns
    assert set(jan.columns) - set(mar.columns) == {"Region"}
    keys = [row["Order ID"] for dataset in (jan, feb, mar) for row in dataset.records()]
    assert keys == [f"{number:04d}" for number in range(1, 301)]
    assert jan.records()[0]["Customer ID"] == "001"
    changed = datasets["schema_changed"]
    assert set(jan.columns) - set(changed.columns) == {"Quantity", "Unit price"}
    assert set(changed.columns) - set(jan.columns) == {"Units", "Discount %"}
    assert changed.records()[1]["Units"] == "two"
    with pytest.raises(PipelineError, match="Quantity"):
        validate_pipeline(changed, sales_steps())
    assert fingerprints == {name: fingerprint(path) for name, path in phase0_sales_workbooks.items()}


def test_dataset_revision_fixtures(phase0_dataset_revisions):
    revisions = {
        name: load_dataset(path).records() for name, path in phase0_dataset_revisions.items()
    }
    old = {row["Customer ID"]: row for row in revisions["old"]}
    new = {row["Customer ID"]: row for row in revisions["new"]}
    assert new.keys() - old.keys() == {"006", "007"}
    assert old.keys() - new.keys() == {"005"}
    assert {key for key in old.keys() & new.keys() if old[key] != new[key]} == {"002", "003", "004"}
    assert new["001"]["Balance"] == "0.00"
    assert [row["Customer ID"] for row in revisions["duplicate"]].count("003") == 2


def test_join_conflict_fixtures(phase0_join_inputs):
    left, right = (load_dataset(path) for path in phase0_join_inputs)
    joined = join_datasets(left, right, ["Order ID"], ["Order ID"], "full")
    assert joined.matched == 1 and len(joined.dataset.rows) == 4
    assert joined.dataset.rows[0].values[-2:] == ("1", "1")
    assert sum(issue.reason == "ambiguous duplicate key" for issue in joined.issues) == 3
    assert {issue.reason for issue in joined.issues} == {
        "missing key", "unmatched key", "ambiguous duplicate key",
    }


def test_v027_workspace_reopens_and_replays(phase0_legacy_workspace):
    catalog, project = phase0_legacy_workspace
    source, = SourceStore(project).list_sources()
    version, = PipelineStore(project).list_versions()
    assert source.path == project.workspace / "sales.csv"
    assert fingerprint(source.path) == source.fingerprint
    assert version.source_revision == source
    assert tuple(step.step_id for step in version.steps) == (
        "exact-repeats", "product-names", "quantity-type", "quantity-positive", "price-valid", "revenue",
    )

    analytics = AnalyticsStore(project)
    historic, = analytics.list_runs()
    assert (historic.status, historic.input_count, historic.accepted, historic.excluded) == (
        "completed", 6, 4, 2,
    )
    original = analytics.clean(historic.run_id)
    original_review = analytics.review(historic.run_id)
    original_logs = analytics.logs(historic.run_id)
    original_quality = analytics.quality(historic.run_id)
    assert sum(row[-1] for row in original) == 430000
    assert len(original_review) == 2 and len(original_logs) == 6 and len(original_quality) == 5
    schedules = ScheduleStore(project)
    schedule, = schedules.list()
    assert schedule.version_id == version.version_id and not schedule.enabled
    assert [(row[1], row[2]) for row in schedules.history()] == [("completed", historic.run_id)]
    assert recover_project(project) == (0, 0)

    reopened = ProjectStore(catalog.catalog_path).active_project()
    assert reopened.project_id == project.project_id
    replay = execute(reopened, version.version_id)
    assert (replay.status, replay.accepted, replay.excluded) == ("completed", 4, 2), replay.error
    reopened_analytics = AnalyticsStore(reopened)
    assert reopened_analytics.clean(replay.run_id) == original
    assert reopened_analytics.get(historic.run_id) == historic
    assert reopened_analytics.clean(historic.run_id) == original
    assert reopened_analytics.review(historic.run_id) == original_review
    assert reopened_analytics.logs(historic.run_id) == original_logs
    assert reopened_analytics.quality(historic.run_id) == original_quality
    assert len(reopened_analytics.list_runs()) == 2
    assert fingerprint(source.path) == source.fingerprint
