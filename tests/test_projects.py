"""Test real project persistence, catalog recovery and the desktop project screen."""

import shutil
import sqlite3
from contextlib import closing

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox, QPushButton

from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.ui.main_window import MainWindow
from dataflow.ui.projects import ProjectDialog


@pytest.fixture
def store(tmp_path):
    return ProjectStore(tmp_path / "catalog.sqlite")


def test_create_and_reopen_across_sessions(store, tmp_path):
    project = store.create_project(" Monthly sales ", "December data", tmp_path / "workspaces")
    assert project.name == "Monthly sales"
    assert project.database_path.is_file()
    assert project.workspace.parent == tmp_path / "workspaces"
    assert store.active_project() == project
    with closing(sqlite3.connect(project.database_path)) as db:
        assert db.execute("SELECT name FROM projects").fetchone()[0] == "Monthly sales"
    reopened = ProjectStore(store.catalog_path)
    assert reopened.active_project() == project
    assert reopened.list_projects() == [project]


def test_close_edit_archive_restore(store, tmp_path):
    project = store.create_project("Sales", "", tmp_path)
    marker = project.workspace / "original.csv"
    marker.write_text("x\n42\n", encoding="utf-8")
    updated = store.update_project(project.project_id, "Sales renamed", "New description")
    assert updated.workspace == project.workspace
    assert updated.project_id == project.project_id
    assert updated.name == "Sales renamed"
    archived = store.set_archived(project.project_id, True)
    assert archived.archived
    assert store.active_project() is None
    assert marker.read_text(encoding="utf-8") == "x\n42\n"
    with pytest.raises(ProjectError, match="Restore"):
        store.activate(project.project_id)
    restored = store.set_archived(project.project_id, False)
    assert not restored.archived
    assert store.active_project() is None
    store.activate(project.project_id)
    store.close_project()
    assert store.active_project() is None
    assert restored.database_path.is_file()


@pytest.mark.parametrize("name", [" ", "", "x" * 101, "line\nbreak"])
def test_invalid_name(store, tmp_path, name):
    with pytest.raises(ProjectError):
        store.create_project(name, "", tmp_path / "workspaces")
    assert not (tmp_path / "workspaces").exists()
    assert not store.list_projects()


def test_duplicate_names_have_distinct_workspaces(store, tmp_path):
    first = store.create_project("Sales", "", tmp_path)
    second = store.create_project("Sales", "", tmp_path)
    assert first.workspace != second.workspace
    assert len(store.list_projects()) == 2


def test_open_existing_from_different_catalog(store, tmp_path):
    project = store.create_project("Research", "", tmp_path)
    second = ProjectStore(tmp_path / "second.sqlite")
    assert not second.list_projects()
    imported = second.register_existing(project.database_path)
    assert imported == project
    assert second.activate(imported.project_id) == project
    second.register_existing(project.database_path)
    assert second.list_projects() == [project]


def test_missing_workspace_can_be_relocated(store, tmp_path):
    project = store.create_project("Research", "", tmp_path)
    relocated = tmp_path / "relocated"
    project.workspace.rename(relocated)
    assert store.active_project() is None
    missing = store.list_projects()[0]
    assert not missing.available
    recovered = store.register_existing(relocated / "project.sqlite")
    assert recovered.project_id == project.project_id
    assert recovered.workspace == relocated
    assert store.activate(project.project_id) == recovered
    assert store.list_projects() == [recovered]


def test_duplicate_copy_prevented(store, tmp_path):
    project = store.create_project("Research", "", tmp_path)
    copy = tmp_path / "copy"
    shutil.copytree(project.workspace, copy)
    with pytest.raises(ProjectError, match="already registered"):
        store.register_existing(copy / "project.sqlite")
    assert store.get(project.project_id).workspace == project.workspace


def test_unrelated_sqlite_is_not_changed(store, tmp_path):
    foreign = tmp_path / "project.sqlite"
    with closing(sqlite3.connect(foreign)) as db:
        db.execute("CREATE TABLE unrelated (name TEXT)")
        db.commit()
    original = foreign.read_bytes()
    with pytest.raises(ProjectError, match="not a supported"):
        store.register_existing(foreign)
    assert foreign.read_bytes() == original
    assert not store.list_projects()


def test_project_dialog_validation_and_creation(qtbot, store, tmp_path):
    dialog = ProjectDialog(store, tmp_path / "workspaces")
    qtbot.addWidget(dialog)
    dialog.show()
    save = dialog.findChild(QPushButton, "saveProjectButton")
    qtbot.mouseClick(save, Qt.MouseButton.LeftButton)
    assert dialog.error_label.isVisible()
    assert dialog.result() != QDialog.DialogCode.Accepted
    dialog.name_input.setText("Sales sample")
    dialog.description_input.setPlainText("Example project")
    qtbot.mouseClick(save, Qt.MouseButton.LeftButton)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert store.active_project().name == "Sales sample"


def test_project_page_real_workflow(qtbot, store, tmp_path, monkeypatch):
    first = store.create_project("Attendance", "", tmp_path)
    second = store.create_project("Sales", "<b>Plain text</b>", tmp_path)
    window = MainWindow(store, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.navigate("projects")
    page = window._pages["projects"]
    assert window.project_label.text() == "Sales"
    assert page.table.rowCount() == 2
    assert page.selected_description.text() == "<b>Plain text</b>"
    assert page.selected_description.textFormat() == Qt.TextFormat.PlainText

    page.search.setText("Attendance")
    assert page.table.rowCount() == 1
    qtbot.mouseClick(page.open_button, Qt.MouseButton.LeftButton)
    assert store.active_project() == first
    assert window.project_label.text() == "Attendance"

    def confirm(*_args, **_kwargs):
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    qtbot.mouseClick(page.archive_button, Qt.MouseButton.LeftButton)
    assert store.active_project() is None
    assert window.project_label.text() == "No project open"
    assert page.archive_button.text() == "Restore"
    page.filter.setCurrentText("Archived")
    assert page.table.rowCount() == 1
    qtbot.mouseClick(page.archive_button, Qt.MouseButton.LeftButton)
    assert page.table.rowCount() == 0
    assert not store.get(first.project_id).archived
    page.filter.setCurrentText("All projects")
    assert page.table.rowCount() == 1
    qtbot.mouseClick(page.open_button, Qt.MouseButton.LeftButton)
    window.navigate("overview")
    assert window._pages["overview"].active_title.text() == "Attendance"
    window.navigate("projects")
    qtbot.mouseClick(page.close_button, Qt.MouseButton.LeftButton)
    assert store.active_project() is None
    assert second.database_path.exists()

