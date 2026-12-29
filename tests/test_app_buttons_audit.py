"""Additional native user journeys for controls not exercised by the phase suites."""

import csv
import sqlite3
import time
from collections import deque
from contextlib import closing
from threading import Event

import pytest
from PySide6.QtCore import QDateTime, QPointF, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from dataflow.engine.pipeline import Step
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.connections import Connection, ConnectionStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.graph_editor import GraphEditor
from dataflow.ui.main_window import MainWindow
from dataflow.ui.step_dialog import StepDialog

COLUMNS = ("ID", "Name", "Value", "Date", "Status")


def write_csv(path, rows, columns=COLUMNS):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def save_source(project, path, columns=COLUMNS):
    return SourceStore(project).save(path, ReadOptions(), fingerprint(path), columns)


@pytest.fixture
def workspace(tmp_path, qtbot):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Full audit", "", tmp_path / "p")
    left, right = tmp_path / "left.csv", tmp_path / "right.csv"
    write_csv(left, [(str(i), f" Name {i} ", str(i), "2026-01-01", "Open") for i in range(1, 131)])
    write_csv(
        right, [(str(i), f" Name {i} ", str(i), "2026-02-01", "Closed") for i in range(100, 231)]
    )
    a, b = save_source(project, left), save_source(project, right)
    steps = [
        Step("trim", "transformation", {"mode": "text", "columns": ["Name"], "operation": "trim"})
    ]
    version = PipelineStore(project).save("Audit clean", a.source_id, steps)
    run = execute(project, version.version_id)
    assert run.status == "completed"
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window._pages["schedules"].timer.stop()
    return window, project, a, b, version, run


def wait(qtbot, page):
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)


def button(parent, name):
    found = parent.findChild(QPushButton, name)
    assert found is not None and found.isEnabled(), name
    found.click()


def schedule_modal(callback, *, timeout_ms=5000):
    timer = QTimer(QApplication.instance())
    timer.setInterval(5)
    deadline = time.monotonic() + (timeout_ms / 1000.0)

    def poll():
        dialog = QApplication.activeModalWidget()
        if dialog is None or not dialog.isVisible():
            if time.monotonic() >= deadline:
                timer.stop()
                timer.deleteLater()
                raise TimeoutError("Timed out waiting for modal dialog.")
            return
        timer.stop()
        timer.deleteLater()
        try:
            callback()
        except BaseException:
            active = QApplication.activeModalWidget()
            if active is not None:
                active.reject()
            raise

    timer.timeout.connect(poll)
    timer.start()
    return timer


def modal_rule(kind="Text standardization", selected=("Name",), operation="trim"):
    def fill():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, StepDialog), type(dialog)
        dialog.kind.setCurrentText(kind)
        if "columns" in dialog.widgets:
            widget = dialog.widgets["columns"][1]
            for i in range(widget.count()):
                item = widget.item(i)
                item.setSelected(item.text() in selected)
        if "operation" in dialog.widgets:
            dialog.widgets["operation"][1].setCurrentText(operation)
        if "column" in dialog.widgets:
            dialog.widgets["column"][1].setCurrentText(selected[0])
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        assert dialog.result_step is not None, dialog.notice.text()

    schedule_modal(fill)


def test_pipeline_editor_and_graph_buttons(workspace, qtbot):
    window, project, source, _, version, _ = workspace
    window.navigate("pipelines")
    page = window._pages["pipelines"]
    page.new.click()
    page.name.setText("UI pipeline")
    page.source.setCurrentIndex(page.source.findData(source.source_id))
    modal_rule()
    button(page, "addStep")
    assert len(page.steps) == 1
    modal_rule(operation="upper")
    button(page, "editStep")
    assert page.steps[0].params["operation"] == "upper"
    modal_rule()
    button(page, "addStep")
    assert len(page.steps) == 2
    first = page.steps[0].step_id
    page.table.selectRow(0)
    button(page, "moveDown")
    assert page.steps[1].step_id == first
    button(page, "moveUp")
    assert page.steps[0].step_id == first
    button(page, "toggleStep")
    assert not page.steps[0].enabled
    button(page, "toggleStep")
    assert page.steps[0].enabled
    page.table.selectRow(1)
    button(page, "removeStep")
    assert len(page.steps) == 1

    def check_graph():
        editor = QApplication.activeModalWidget()
        assert isinstance(editor, GraphEditor)
        button(editor, "graphArrange")
        button(editor, "graphFit")
        editor.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

    schedule_modal(check_graph)
    page.graph_button.click()
    assert page.graph_mode
    page.linear_button.click()
    assert not page.graph_mode
    page.preview.click()
    wait(qtbot, page)
    assert page.after.rowCount() == 100
    page.save.click()
    assert page.version.version_no == 1 and not page.dirty
    page.run.click()
    wait(qtbot, window._pages["history"])
    assert AnalyticsStore(project).list_runs()[0].accepted == 130
    window.navigate("pipelines")
    button(page, "pipelineImport")
    assert window.current_page == "import"
    editor = GraphEditor(source.columns, list(version.steps))
    qtbot.addWidget(editor)
    editor.show()
    modal_rule()
    button(editor, "graphAdd")
    assert len(editor.steps) == 2
    first, second = [s.step_id for s in editor.steps]
    editor.start.setCurrentIndex(editor.start.findData(first))
    editor.end.setCurrentIndex(editor.end.findData(second))
    button(editor, "graphConnect")
    assert first in editor.steps[1].depends_on
    button(editor, "graphDisconnect")
    assert first not in editor.steps[1].depends_on
    editor.nodes[second].setSelected(True)
    modal_rule(operation="lower")
    button(editor, "graphEdit")
    assert editor.steps[1].params["operation"] == "lower"
    editor.nodes[second].setSelected(True)
    button(editor, "graphRemove")
    assert len(editor.steps) == 1
    editor.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()


def test_pipeline_studio_editor_all_nodes(workspace, qtbot, tmp_path, monkeypatch):
    window, project, a, b, version, _ = workspace
    database = tmp_path / "destination.sqlite"
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("CREATE TABLE placeholder (id INTEGER)")
        conn.commit()
    profile = ConnectionStore(project).save(
        Connection("Audit destination", "SQLite", str(database))
    )
    window.navigate("workflow")
    page = window._pages["workflow"]
    choices = deque()
    names = deque()

    def item_choice(_parent, _title, _prompt, items, _index=0, _editable=False):
        wanted = choices.popleft()
        return next(item for item in items if wanted in item), True

    def text_choice(_parent, _title, prompt, *args, **kwargs):
        if prompt == "Schema":
            return "main", True
        if prompt == "Table":
            return "joined", True
        return names.popleft(), True

    monkeypatch.setattr(QInputDialog, "getItem", item_choice)
    monkeypatch.setattr(QInputDialog, "getText", text_choice)
    monkeypatch.setattr(QInputDialog, "getInt", lambda *args: (2, True))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def add(kind, name, answers, rule=False):
        names.append(name)
        choices.extend(answers)
        page.kind.setCurrentText(kind)
        previous = len(page.nodes)
        if rule:
            modal_rule()
        page.add.click()
        assert len(page.nodes) == previous + 1, page.notice.text()
        assert not choices and not names
        return page.nodes[-1]

    left = add("source", "Left source", [a.title, "Pin current"])
    right = add("source", "Right source", [b.title, "Follow latest"])
    rule = add("rule", "Clean left", [left.name], rule=True)
    appended = add("append", "Combined rows", [rule.name, right.name])
    joined = add("join", "Matched rows", [rule.name, right.name, "ID", "ID", "inner"])
    output = add("output", "Append output", [appended.name])
    destination = add("destination", "Publish join", [joined.name, profile.name, "New table"])
    page.selection.setCurrentIndex(page.selection.findData(output.node_id))
    choices.append(appended.name)
    names.append("Renamed output")
    page.edit.click()
    assert any(n.name == "Renamed output" for n in page.nodes)
    page.selection.setCurrentIndex(page.selection.findData(left.node_id))
    page.remove.click()
    assert "downstream" in page.notice.text() and len(page.nodes) == 7
    page.selection.setCurrentIndex(page.selection.findData(output.node_id))
    page.remove.click()
    assert len(page.nodes) == 6
    output = add("output", "Append output", [appended.name])
    page.items[output.node_id].setPos(QPointF(900, 250))
    assert next(n.position for n in page.nodes if n.node_id == output.node_id) == (900.0, 250.0)
    page.name.setText("Full UI workflow")
    page.save.click()
    assert page.saved_version
    page.preview.click()
    wait(qtbot, page)
    assert page.results[appended.node_id].log["rows_out"] == 261
    assert page.results[joined.node_id].log["matched"] == 31
    page.run.click()
    wait(qtbot, page)
    history = WorkflowStore(project).history()[0]
    assert (
        history["status"] == "completed"
        and history["outputs"][destination.node_id]["publication"] == "completed"
    )
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT count(*) FROM joined").fetchone()[0] == 31
    page.refresh_sources()
    page.history.setCurrentIndex(1)
    page.history_view.click()
    assert "completed" in page.log.toPlainText()
    page.new.click()
    assert not page.nodes
    choices.append(version.name)
    page.convert.click()
    assert len(page.nodes) == 3 and page.nodes[-1].kind == "output"
    assert page.saved_version is None
    page.preview.click()
    page.cancel.click()
    wait(qtbot, page)
    assert "cancel" in page.notice.text().lower()


def test_database_and_schema_guard_buttons(workspace, qtbot, tmp_path, monkeypatch):
    window, project, a, _, version, _ = workspace
    database = tmp_path / "live.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE source (ID TEXT, Name TEXT)")
        db.execute("INSERT INTO source VALUES ('1','One')")
    window.navigate("connections")
    page = window._pages["connections"]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(database), ""))
    page.name.setText("Live audit")
    page.browse.click()
    assert page.database.text() == str(database)
    page.save.click()
    page.test.click()
    wait(qtbot, page)
    page.columns.click()
    wait(qtbot, page)
    assert page.table.rowCount() == 2
    page.extract.click()
    wait(qtbot, page)
    snapshot = ConnectionStore(project).extraction_history()[0]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("ALTER TABLE source ADD COLUMN City TEXT")
    page.refresh_sources()
    page.refresh.setCurrentIndex(1)
    assert page.refresh.currentData() == snapshot["source_id"]
    page.impact.click()
    wait(qtbot, page)
    assert any("City" in page.table.item(r, 1).text() for r in range(page.table.rowCount()))
    page.extract.click()
    wait(qtbot, page)
    assert len(ConnectionStore(project).extraction_history()) == 2

    candidate = tmp_path / "rename.csv"
    write_csv(
        candidate,
        [("1", " X ", "2", "2026-01-01", "Open")],
        ("ID", "FullName", "Value", "Date", "Status"),
    )
    window.navigate("schema_guard")
    schema = window._pages["schema_guard"]
    schema.source.setCurrentIndex(schema.source.findData(a.source_id))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(candidate), ""))
    schema.browse.click()
    schema.check.click()
    wait(qtbot, schema)
    assert schema.report and schema.report.changes
    schema.save_source.click()
    wait(qtbot, schema)
    schema.mapping.setPlainText("FullName=Name")
    schema.version.setCurrentIndex(schema.version.findData(version.version_id))
    schema.save_version.click()
    wait(qtbot, schema)
    corrected = next(
        v
        for v in PipelineStore(project).list_versions()
        if v.pipeline_id == version.pipeline_id and v.version_no == 2
    )
    assert execute(project, corrected.version_id).accepted == 1


def test_dashboard_pagination_and_automation_controls(workspace, qtbot, tmp_path, monkeypatch):
    window, project, a, _, version, run = workspace
    window.navigate("dashboard", run.run_id)
    page = window._pages["dashboard"]
    wait(qtbot, page)
    page.group.setCurrentText("ID")
    page.apply.click()
    wait(qtbot, page)
    assert page.table.rowCount() == 100
    page.next.click()
    assert page.table.rowCount() == 30
    page.previous.click()
    page.table.selectRow(0)
    page.drill.click()
    wait(qtbot, page)
    assert page.drill_table.rowCount() == 1
    page.drill_all.click()
    wait(qtbot, page)
    page.drill_next.click()
    wait(qtbot, page)
    assert page.drill_table.rowCount() == 30
    page.drill_previous.click()
    wait(qtbot, page)
    page.filter_column.setCurrentText("Status")
    wait(qtbot, page)
    page.filter_value.setCurrentText("Open")
    page.add_filter.click()
    assert page.extra_filters
    page.clear_filters.click()
    assert not page.extra_filters
    page.dashboard_name.setText("Audit dashboard")
    page.save_dashboard.click()
    newer = execute(project, version.version_id)
    page.refresh_run.click()
    wait(qtbot, page)
    assert page.selection.currentData() == newer.run_id
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.delete_dashboard.click()
    from dataflow.storage.dashboards import DashboardStore

    assert not DashboardStore(project).list()

    window.navigate("schedules")
    automation = window._pages["schedules"]
    automation.version.setCurrentIndex(automation.version.findData(version.version_id))
    automation.when.setDateTime(QDateTime.currentDateTime().addDays(1))
    automation.interval.setValue(15)
    automation.add.click()
    schedule = ScheduleStore(project).list()[0]
    automation.selection.setCurrentIndex(automation.selection.findData(schedule.schedule_id))
    automation.disable.click()
    assert not ScheduleStore(project).list()[0].enabled
    automation.enable.click()
    assert ScheduleStore(project).list()[0].enabled
    automation.trigger_version.setCurrentIndex(
        automation.trigger_version.findData(version.version_id)
    )
    automation.trigger_source.setCurrentIndex(automation.trigger_source.findData(a.source_id))
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args: (str(tmp_path / "incoming.csv"), "")
    )
    automation.trigger_browse.click()
    assert automation.trigger_path.text().endswith("incoming.csv")


def test_run_cancel_and_overview_actions(workspace, qtbot, monkeypatch, tmp_path):
    window, project, _, _, version, run = workspace
    from dataflow.ui import run_history

    original = run_history.execute
    entered = Event()

    def wait_for_cancel(*args, **kwargs):
        entered.set()
        deadline = time.monotonic() + 10
        while not kwargs["is_cancelled"]() and time.monotonic() < deadline:
            time.sleep(0.005)
        return original(*args, **kwargs)

    monkeypatch.setattr(run_history, "execute", wait_for_cancel)
    window.navigate("history")
    history = window._pages["history"]
    history.versions.setCurrentIndex(history.versions.findData(version.version_id))
    history.start.click()
    qtbot.waitUntil(entered.is_set, timeout=5000)
    history.cancel.click()
    wait(qtbot, history)
    assert AnalyticsStore(project).list_runs()[0].status == "cancelled"
    assert AnalyticsStore(project).get(run.run_id).status == "completed"
    history.selection.setCurrentIndex(history.selection.findData(run.run_id))
    history.reports.click()
    assert window.current_page == "reports"
    reports = window._pages["reports"]
    reports.kind.setCurrentText("Quality report")
    reports.format.setCurrentText("PDF")
    dest = tmp_path / "button-report.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(dest), "PDF"))
    reports.export.click()
    wait(qtbot, reports)
    assert dest.read_bytes().startswith(b"%PDF")
    window.navigate("overview")
    overview = window._pages["overview"]
    overview.run_action.click()
    assert window.current_page == "history"
    window.navigate("overview")

    def close_review():
        dialog = QApplication.activeModalWidget()
        dialog.accept()

    schedule_modal(close_review)
    overview.review.click()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is None, timeout=5000)
    window.project_label.click()
    assert window.current_page == "projects"


def test_import_bulk_and_navigation_buttons(workspace, qtbot, tmp_path, monkeypatch):
    window, _project, a, b, _, _ = workspace
    window.navigate("import")
    page = window._pages["import"]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(a.path), "CSV"))
    page.browse.click()
    assert page.path.text() == str(a.path)
    page.preview_button.click()
    wait(qtbot, page)
    assert page.table.rowCount() == 100
    page.save_button.click()
    wait(qtbot, page)
    page.profile_button.click()
    assert window.current_page == "profile"
    button(window._pages["profile"], "profileImport")
    assert window.current_page == "import"

    extra = tmp_path / "extra"
    extra.mkdir()
    write_csv(extra / "extra.csv", [("500", "Extra", "1", "2026-01-01", "Open")])
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames", lambda *args: ([str(a.path), str(b.path)], "")
    )
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(extra))
    page.bulk_button.click()
    dialog = page.bulk_dialog
    dialog.add_files.click()
    dialog.add_folder.click()
    assert dialog.file_table.rowCount() == 3
    dialog.file_table.selectRow(2)
    dialog.remove.click()
    assert dialog.file_table.rowCount() == 2
    dialog.inspect.click()
    dialog.cancel.click()
    qtbot.waitUntil(lambda: dialog.task is None, timeout=15000)
    assert dialog.published_source is None
    dialog.inspect.click()
    qtbot.waitUntil(lambda: dialog.task is None, timeout=15000)
    assert dialog.plan and dialog.plan.count == 261
    dialog.preview_button.click()
    assert dialog.preview_table.rowCount() == 100
    dialog.publish.click()
    qtbot.waitUntil(lambda: page.bulk_dialog is None, timeout=20000)
    assert page.origins_button.isEnabled()

    def origins():
        modal = QApplication.activeModalWidget()
        button(modal, "closeBulkOrigins")

    schedule_modal(origins)
    page.origins_button.click()
    page.bulk_button.click()
    page.bulk_dialog.close_button.click()
    assert page.bulk_dialog is None

    # Cancel the quality suggestions dialog, when the profile has suggested rules.
    window.navigate("profile")
    profile = window._pages["profile"]
    profile.scan.click()
    wait(qtbot, profile)
    if profile.assistant.isEnabled():

        def cancel_suggestions():
            button(QApplication.activeModalWidget(), "cancelQualitySuggestions")

        schedule_modal(cancel_suggestions)
        profile.assistant.click()
        assert window.current_page == "profile"


def test_datatime_lineage_and_review_buttons(workspace, qtbot, tmp_path, monkeypatch):
    from dataflow.storage.source_revisions import RevisionStore

    window, project, _, _, _, run = workspace
    path = tmp_path / "history.csv"
    write_csv(path, [(str(i), "Before", str(i), "2026-01-01", "Open") for i in range(1, 131)])
    source = save_source(project, path)
    window.navigate("datatime")
    page = window._pages["datatime"]
    page.source.setCurrentIndex(page.source.findData(source.source_id))
    page.capture.click()
    wait(qtbot, page)
    old = RevisionStore(project).list(source.source_id)[0]
    page.history.click()
    wait(qtbot, page)
    assert RevisionStore(project).enabled(source.source_id)
    write_csv(path, [(str(i), "Middle", str(i), "2026-01-01", "Open") for i in range(1, 131)])
    SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), COLUMNS, source_id=source.source_id
    )
    write_csv(path, [(str(i), "After", str(i), "2026-01-01", "Open") for i in range(1, 131)])
    SourceStore(project).save(
        path, ReadOptions(), fingerprint(path), COLUMNS, source_id=source.source_id
    )
    page.refresh_sources()
    new = RevisionStore(project).list(source.source_id)[0]
    page.old.setCurrentIndex(page.old.findData(old.revision_id))
    page.new.setCurrentIndex(page.new.findData(new.revision_id))
    page.key.setCurrentText("ID")
    page.compare_button.click()
    wait(qtbot, page)
    assert page.comparison.counts["Modified"] == 130 and page.table.rowCount() == 100
    page.next.click()
    assert page.table.rowCount() == 30
    page.previous.click()
    assert page.table.rowCount() == 100
    out = tmp_path / "differences.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(out), "CSV"))
    page.export.click()
    wait(qtbot, page)
    assert out.is_file()
    previous = len(SourceStore(project).list_sources())
    page.restore.click()
    wait(qtbot, page)
    assert len(SourceStore(project).list_sources()) == previous + 1
    page.source.setCurrentIndex(page.source.findData(source.source_id))
    page.history.click()
    wait(qtbot, page)
    assert not RevisionStore(project).enabled(source.source_id)
    page.keep.setValue(1)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.prune.click()
    wait(qtbot, page)
    assert len(RevisionStore(project).list(source.source_id)) < 3

    window.navigate("lineage")
    trace = window._pages["lineage"]
    trace.run.setCurrentIndex(trace.run.findData(run.run_id))
    trace.column.setCurrentText("ID")
    trace.search_value.setText("10")
    trace.search.click()
    wait(qtbot, trace)
    assert trace.row.value() == 10
    trace.trace_button.click()
    wait(qtbot, trace)
    assert trace.trace.row == 10
    out = tmp_path / "lineage.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(out), "CSV"))
    trace.export.click()
    wait(qtbot, trace)
    assert out.is_file()

    window.navigate("overview")
    overview = window._pages["overview"]

    def review():
        dialog = QApplication.activeModalWidget()
        button(dialog, "review_all")
        button(dialog, "reviewNext")
        assert dialog.table.rowCount() == 30
        button(dialog, "reviewPrevious")
        button(dialog, "review_excluded")
        assert dialog.table.rowCount() == 0
        button(dialog, "closeRunReview")

    schedule_modal(review)
    overview.review.click()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is None, timeout=5000)


def test_sql_buttons_and_cancel(workspace, qtbot, tmp_path, monkeypatch):
    window, _project, _, _, _, _ = workspace
    window.navigate("sql")
    page = window._pages["sql"]
    page.tables.setCurrentRow(0)
    page.insert.click()
    alias = page.datasets[0].alias
    page.editor.setPlainText(f'SELECT * FROM "{alias}";')
    page.run.click()
    wait(qtbot, page)
    assert len(page.result.rows) >= 130
    page.next.click()
    assert page.table.rowCount() >= 30
    page.previous.click()
    assert page.table.rowCount() == 100
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Audit selection", True))
    sql = page.editor.toPlainText()
    page.save.click()
    page.history.setCurrentIndex(
        next(
            i for i in range(page.history.count()) if "Audit selection" in page.history.itemText(i)
        )
    )
    page.editor.clear()
    page.load.click()
    assert page.editor.toPlainText() == sql
    out = tmp_path / "query.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(out), "CSV"))
    page.export.click()
    wait(qtbot, page)
    assert out.exists()
    page.editor.setPlainText(f'SELECT * FROM "{alias}";')
    page.run.click()
    page.cancel.click()
    wait(qtbot, page)
    assert "cancel" in page.notice.text().lower()


def test_project_dialog_and_empty_links(workspace, qtbot, tmp_path, monkeypatch):
    window, project, _, _, _, _ = workspace
    window.navigate("projects")
    page = window._pages["projects"]
    folder = tmp_path / "new-projects"
    folder.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(folder))

    def cancel_project():
        dialog = QApplication.activeModalWidget()
        button(dialog, "browseFolderButton")
        assert dialog.folder_input.text() == str(folder)
        button(dialog, "cancelProjectButton")

    schedule_modal(cancel_project)
    button(page, "newProjectButton")
    assert len(window.store.list_projects()) == 1

    def make_project():
        dialog = QApplication.activeModalWidget()
        dialog.name_input.setText("Second audit")
        button(dialog, "browseFolderButton")
        button(dialog, "saveProjectButton")

    schedule_modal(make_project)
    button(page, "newProjectButton")
    assert len(window.store.list_projects()) == 2
    new = window.store.active_project()
    assert new.name == "Second audit"

    def edit_project():
        dialog = QApplication.activeModalWidget()
        dialog.name_input.setText("Edited audit")
        button(dialog, "saveProjectButton")

    schedule_modal(edit_project)
    page.edit_button.click()
    assert window.store.active_project().name == "Edited audit"
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args: (str(project.database_path), "")
    )
    button(page, "openExistingButton")
    assert window.store.active_project().project_id == project.project_id
    page.close_button.click()
    assert window.store.active_project() is None
    window.navigate("import")
    button(window._pages["import"], "back_import")
    assert window.current_page == "projects"


def test_remaining_engine_and_recovery_entry_points(workspace, capsys):
    from dataflow.app import check_environment
    from dataflow.engine.demo import main as demo_main
    from dataflow.storage.pipelines import PipelineStore
    from dataflow.storage.recovery import recover_catalog

    window, project, a, _, _version, run = workspace
    assert check_environment() == 0
    assert demo_main(["--dataset", "both"]) == 0
    assert "Stage C sample checks passed" in capsys.readouterr().out
    store = AnalyticsStore(project)
    assert store.distinct_values(run, "Status") == ["Open"]
    matched, skipped, total, groups = store.summarize(
        run,
        group="Status",
        measure="Value",
        operation="sum",
        filter_column="Status",
        filter_value="Open",
    )
    assert (matched, skipped, total) == (130, 0, 8515)
    assert groups == [("Open", 8515)]
    assert (
        store.summarize(
            run, group=None, measure=None, operation="count", filter_column=None, filter_value=None
        )[2]
        == 130
    )
    assert store.summarize(
        run,
        group="Status",
        measure=None,
        operation="count",
        filter_column="Status",
        filter_value="Open",
    )[3] == [("Open", 130)]
    interrupted = store.start(PipelineStore(project).list_versions()[0], a)
    recovered, errors = recover_catalog(window.store)
    assert recovered >= 1 and not errors and store.get(interrupted).status == "failed"


def test_remaining_ui_functions(workspace, qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QToolTip

    from dataflow.engine.workflow import Node
    from dataflow.ui.dashboard import BarChart

    window, project, a, _b, version, _run = workspace
    window.navigate("overview")
    button(window._pages["overview"], "open_pipelines")
    assert (
        window.current_page == "pipelines"
        and window._pages["pipelines"].saved.currentData() == version.version_id
    )
    window.navigate("connections")
    connection = window._pages["connections"]
    connection.kind.setCurrentText("PostgreSQL")
    assert (
        connection.schema.text() == "public"
        and connection.password.isEnabled()
        and not connection.browse.isEnabled()
    )
    connection.kind.setCurrentText("DuckDB")
    assert (
        connection.schema.text() == "main"
        and not connection.password.isEnabled()
        and connection.browse.isEnabled()
    )
    connection.kind.setCurrentText("SQLite")
    assert connection.browse.isEnabled()
    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(650, 330)
    chart.show()
    for kind in ("bar", "column", "line", "distribution"):
        chart.set_values([("Negative", -10), ("Positive", 15), ("Zero", 0)], kind)
        pixmap = chart.grab()
        assert not pixmap.isNull() and len(chart.regions) >= 2
        point = chart.regions[0][0].center()
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            point,
            QPointF(chart.mapToGlobal(point.toPoint())),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(chart, event)
        assert QToolTip.text() == "Negative: -10"
        assert chart.regions[0][1] == "Negative"
    chart.set_values([], "bar")
    assert not chart.grab().isNull() and not chart.regions
    window.navigate("workflow")
    studio = window._pages["workflow"]
    studio.nodes = [
        Node("left", "source", "Left", params={"source_id": a.source_id}),
        Node("out", "output", "Output", ("left",)),
    ]
    studio._render()
    studio.items["out"].setSelected(True)
    assert studio.selection.currentData() == "out"

    window.navigate("projects")
    page = window._pages["projects"]
    bad = tmp_path / "invalid.sqlite"
    bad.write_text("Not a DataFlow project", encoding="utf-8")
    original = bad.read_bytes()
    errors = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(bad), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    button(page, "openExistingButton")
    assert (
        errors
        and bad.read_bytes() == original
        and window.store.active_project().project_id == project.project_id
    )


def test_quality_suggestions_cancel_and_attendance_template(
    phase0_legacy_workspace, qtbot, tmp_path
):
    from dataflow.engine.demo import resource_samples

    catalog, project = phase0_legacy_workspace
    window = MainWindow(catalog, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window._pages["schedules"].timer.stop()
    window.navigate("profile")
    profile = window._pages["profile"]
    profile.scan.click()
    wait(qtbot, profile)
    assert profile.assistant.isEnabled()
    schedule_modal(lambda: button(QApplication.activeModalWidget(), "cancelQualitySuggestions"))
    profile.assistant.click()
    assert window.current_page == "profile"
    path = tmp_path / "attendance.xlsx"
    path.write_bytes((resource_samples() / "attendance.xlsx").read_bytes())
    options = ReadOptions(sheet="Attendance")
    from dataflow.engine.readers import preview_dataset

    source = SourceStore(project).save(
        path, options, fingerprint(path), preview_dataset(path, options).columns
    )
    window.navigate("pipelines")
    page = window._pages["pipelines"]
    page.new.click()
    page.source.setCurrentIndex(page.source.findData(source.source_id))
    page.name.setText("Attendance UI audit")
    page.template.setCurrentText("Attendance example")
    page.load_template.click()
    page.preview.click()
    wait(qtbot, page)
    assert page.before.rowCount() == 5 and page.after.rowCount() == 3
    page.save.click()
    page.run.click()
    wait(qtbot, window._pages["history"])
    run = next(r for r in AnalyticsStore(project).list_runs() if r.name == "Attendance UI audit")
    assert (run.input_count, run.accepted, run.excluded) == (5, 3, 2)
