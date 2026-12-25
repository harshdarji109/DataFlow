import pytest

from dataflow.engine.dataset_diff import as_query_result, choices, compare
from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.reports.exporters import export_query
from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


def save(project, path, source_id=None):
    return SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), preview_dataset(path).columns, source_id=source_id
    )


def test_revisions_compare_restore_and_retention(tmp_path, phase0_dataset_revisions):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("DataTime", "", tmp_path / "projects")
    old_source = save(project, phase0_dataset_revisions["old"])
    store = RevisionStore(project)
    first = store.capture(old_source.source_id, enable=True)
    pin = PipelineStore(project).save(
        "Pinned", old_source.source_id, [Step("dedupe", "duplicates")]
    )
    assert pin.source_revision.fingerprint == first.source.fingerprint
    assert store.capture(old_source.source_id).revision_id == first.revision_id
    second_source = save(project, phase0_dataset_revisions["new"], old_source.source_id)
    second = next(r for r in store.list() if r.source.fingerprint == second_source.fingerprint)
    lookup = {c.identifier: c for c in choices(project)}
    result = compare(project, lookup[first.revision_id], lookup[second.revision_id], "Customer ID")
    assert result.counts == {"Unchanged": 1, "Modified": 3, "Removed": 1, "Added": 2}
    assert len(result.differences) == 6
    export_query(project, as_query_result(result), tmp_path / "comparison.csv")
    with pytest.raises(ProjectError, match="managed source revision"):
        export_query(project, as_query_result(result), first.source.path, overwrite=True)
    restored = store.restore(first.revision_id)
    assert restored.source_id != old_source.source_id and restored.path != first.source.path
    assert fingerprint(restored.path) == first.source.fingerprint
    third = save(project, phase0_dataset_revisions["duplicate"], old_source.source_id)
    third_revision = next(
        r
        for r in store.list()
        if r.source.fingerprint == third.fingerprint and r.source.source_id == old_source.source_id
    )
    lookup = {c.identifier: c for c in choices(project)}
    conflict = compare(
        project, lookup[second.revision_id], lookup[third_revision.revision_id], "Customer ID"
    )
    assert conflict.counts["Ambiguous"] == 1
    assert store.storage_bytes() > 0
    eligible = store.prune_candidates(old_source.source_id, 1)
    assert [r.revision_id for r in eligible] == [second.revision_id]
    count, freed = store.prune(old_source.source_id, 1, [second.revision_id])
    assert count == 1 and freed > 0 and first.source.path.exists()
    reopened = ProjectStore(catalog.catalog_path).active_project()
    assert len(RevisionStore(reopened).list(old_source.source_id)) == 2


def test_datatime_desktop(phase0_legacy_workspace, qtbot):
    catalog, project = phase0_legacy_workspace
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("datatime")
    page = window._pages["datatime"]
    page.capture.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert len(RevisionStore(project).list()) == 1
    assert page.old.count() == 2
    page.compare_button.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.comparison and page.table.rowCount() > 0
