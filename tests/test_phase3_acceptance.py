"""Exercise the Phase 3 desktop workflow across two separate application processes."""

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from dataflow import __version__
from dataflow.storage.metadata import ProjectStore
from dataflow.ui.main_window import MainWindow
from dataflow.ui.projects import ProjectDialog


def _click(button):
    assert button.isEnabled()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def _modal_action(button, dialog_type, action):
    errors = []

    def fill_dialog():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, dialog_type)
            action(dialog)
        except (AssertionError, AttributeError, RuntimeError) as exc:
            errors.append(exc)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, fill_dialog)
    _click(button)
    assert not errors, errors


def _fill_project(dialog, name, description):
    dialog.name_input.setText(name)
    dialog.description_input.setPlainText(description)
    _click(dialog.findChild(QPushButton, "saveProjectButton"))


def _select(page, name):
    page.search.setText(name)
    assert page.table.rowCount() == 1
    page.table.selectRow(0)
    assert page.selected_title.text() == name


def _run_workflow(stage, root):
    app = QApplication([])
    app.setApplicationName("DataFlow")
    store = ProjectStore(root / "catalog.sqlite")
    window = MainWindow(store, root / "workspaces")
    window.resize(1440, 900)
    window.show()
    app.processEvents()
    assert window.isVisible()
    assert __version__ in window.statusBar().currentMessage()
    page = window._pages["projects"]
    if stage == "create":
        assert window.project_label.text() == "No project open"
        _click(window._buttons["projects"])
        new = page.findChild(QPushButton, "newProjectButton")
        _modal_action(new, ProjectDialog, lambda dialog: _fill_project(dialog, "Sales Demo", "Sales"))
        assert window.project_label.text() == "Sales Demo"
        first = store.active_project()
        assert first.database_path.is_file()
        marker = first.workspace / "sample.csv"
        marker.write_text("amount\n42\n", encoding="utf-8")
        _modal_action(new, ProjectDialog, lambda dialog: _fill_project(dialog, "Attendance Demo", "MCA"))
        assert page.table.rowCount() == 2
        assert window.project_label.text() == "Attendance Demo"
        _select(page, "Sales Demo")
        _click(page.open_button)
        assert window.project_label.text() == "Sales Demo"
        _modal_action(
            page.edit_button, ProjectDialog,
            lambda dialog: _fill_project(dialog, "Sales Updated", "Edited description"),
        )
        _select(page, "Sales Updated")
        assert page.selected_description.text() == "Edited description"
        assert store.active_project().workspace == first.workspace
        _click(page.close_button)
        assert window.project_label.text() == "No project open"
        _click(page.open_button)
        _click(window._buttons["overview"])
        assert window._pages["overview"].active_title.text() == "Sales Updated"
        assert window.project_label.text() == "Sales Updated"
        print("CREATE, SWITCH, EDIT, CLOSE, REOPEN, OVERVIEW: PASS", flush=True)
    else:
        assert window.project_label.text() == "Sales Updated"
        assert window._pages["overview"].active_title.text() == "Sales Updated"
        _click(window._buttons["projects"])
        assert page.table.rowCount() == 2
        _select(page, "Sales Updated")
        assert page.selected_description.text() == "Edited description"
        workspace = store.active_project().workspace
        _modal_action(
            page.archive_button, QMessageBox,
            lambda dialog: _click(dialog.button(QMessageBox.StandardButton.Yes)),
        )
        assert window.project_label.text() == "No project open"
        assert (workspace / "sample.csv").read_text(encoding="utf-8") == "amount\n42\n"
        assert page.archive_button.text() == "Restore"
        page.filter.setCurrentText("Archived")
        assert page.table.rowCount() == 1
        _click(page.archive_button)
        assert page.table.rowCount() == 0
        page.filter.setCurrentText("Available")
        _select(page, "Sales Updated")
        _click(page.open_button)
        assert window.project_label.text() == "Sales Updated"
        page.search.setText("")
        assert page.table.rowCount() == 2
        page.search.setText("not a project")
        assert page.table.rowCount() == 0
        print("RESTART, ARCHIVE, RESTORE, SEARCH, FILTER, FILE PRESERVATION: PASS", flush=True)
    window.close()
    app.processEvents()


def test_phase3_complete_workflow_across_process_restart(tmp_path):
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONPATH"] = os.pathsep.join(str(path) for path in sys.path if path)
    for stage in ("create", "restart"):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), stage, str(tmp_path)],
            env=env, capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout.strip())


if __name__ == "__main__":
    _run_workflow(sys.argv[1], Path(sys.argv[2]))
