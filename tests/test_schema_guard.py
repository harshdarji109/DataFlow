from datetime import UTC, datetime, timedelta

import pytest
from openpyxl import Workbook

from dataflow.engine.demo import sales_steps
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.engine.schema_guard import inspect_schema, save_candidate, save_mapped_version
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


@pytest.fixture
def prepared(tmp_path, phase0_sales_workbooks):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Schema review", "", tmp_path / "projects")
    path = phase0_sales_workbooks["jan"]
    options = ReadOptions(sheet="Sales")
    source = SourceStore(project).save(
        path, options, fingerprint(path), preview_dataset(path, options).columns
    )
    version = PipelineStore(project).save("Sales", source.source_id, sales_steps())
    ScheduleStore(project).save(version.version_id, datetime.now(UTC) + timedelta(days=1))
    return catalog, project, source, version


def test_schema_guard_impact_and_mapping(prepared, phase0_sales_workbooks, tmp_path):
    _, project, source, version = prepared
    assert not inspect_schema(project, source).changes
    report = inspect_schema(project, source, phase0_sales_workbooks["schema_changed"])
    assert {c.column for c in report.changes if c.kind == "Removed"} == {"Quantity", "Unit price"}
    assert report.suggestions["Units"] == "Quantity"
    assert report.impacts[0].compatibility == "Breaking" and report.impacts[0].schedules == 1
    assert "Pinned · available" == report.impacts[0].binding
    candidate = tmp_path / "renamed.xlsx"
    workbook = Workbook()
    workbook.active.title = "Sales"
    workbook.active.append(["Units" if c == "Quantity" else c for c in source.columns])
    workbook.active.append(["0001", "001", "Mouse", 2, 10, "West"])
    workbook.save(candidate)
    workbook.close()
    report = inspect_schema(project, source, candidate)
    updated = save_candidate(project, report)
    corrected = save_mapped_version(project, version.version_id, updated, {"Units": "Quantity"})
    assert corrected.version_no == 2
    assert execute(project, corrected.version_id).accepted == 1
    assert execute(project, version.version_id).accepted == 100
    assert fingerprint(source.path) == source.fingerprint


def test_schema_guard_desktop(prepared, phase0_sales_workbooks, qtbot):
    catalog, _, _, _ = prepared
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("schema_guard")
    page = window._pages["schema_guard"]
    page.path.setText(str(phase0_sales_workbooks["schema_changed"]))
    page.check.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.report and page.changes.rowCount() > 0
    assert page.impacts.rowCount() == 1 and "Units=Quantity" in page.mapping.toPlainText()
