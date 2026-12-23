"""Verify desktop startup and Phase 2 navigation."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton

from dataflow.storage.metadata import ProjectStore
from dataflow.ui.main_window import MainWindow
from dataflow.ui.pages import PAGES


def test_window_starts(qtbot, tmp_path):
    window = MainWindow(ProjectStore(tmp_path / "catalog.sqlite"), tmp_path / "projects")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(window.isVisible)
    assert window.windowTitle() == "DataFlow"
    assert window.findChild(QLabel, "appTitle").text() == "DataFlow"
    assert "Phase 27" in window.statusBar().currentMessage()
    assert window.current_page == "overview"


@pytest.fixture
def window(qtbot, tmp_path):
    instance = MainWindow(ProjectStore(tmp_path / "catalog.sqlite"), tmp_path / "projects")
    qtbot.addWidget(instance)
    instance.show()
    qtbot.waitUntil(instance.isVisible)
    return instance


@pytest.mark.parametrize("page", PAGES)
def test_sidebar_navigation(qtbot, window, page):
    button = window.findChild(QPushButton, f"nav_{page}")
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert window.current_page == page
    assert window.page_title.text() == PAGES[page].title
    assert window.stack.currentWidget().widget() is window._pages[page]
    assert button.isChecked()
    assert sum(b.isChecked() for b in window._buttons.values()) == 1
    assert window.project_label.text() == "No project open"


@pytest.mark.parametrize(
    ("button_name", "target"),
    [
        ("openProjectsButton", "projects"),
        ("open_import", "import"),
        ("open_pipelines", "pipelines"),
        ("open_dashboard", "dashboard"),
    ],
)
def test_overview_actions(qtbot, window, button_name, target):
    button = window.findChild(QPushButton, button_name)
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert window.current_page == target
    assert window._buttons[target].isChecked()


def test_placeholder_project_link(qtbot, window):
    window.navigate("profile")
    qtbot.mouseClick(window.findChild(QPushButton, "back_profile"), Qt.MouseButton.LeftButton)
    assert window.current_page == "projects"
    qtbot.mouseClick(window.findChild(QPushButton, "nav_overview"), Qt.MouseButton.LeftButton)
    assert window.current_page == "overview"


def test_unknown_page(window):
    with pytest.raises(ValueError, match="Unknown page"):
        window.navigate("unregistered")
    assert window.current_page == "overview"


def test_reports_label(window):
    button = window.findChild(QPushButton, "nav_reports")
    assert button.text() == "Reports && exports"
