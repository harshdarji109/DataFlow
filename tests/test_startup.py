"""Verify desktop startup and navigation."""

import pytest
from PySide6.QtCore import QAbstractEventDispatcher, QObject, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton

from dataflow import __version__
from dataflow.app import main
from dataflow.storage import recovery
from dataflow.storage.metadata import ProjectStore
from dataflow.ui.main_window import MainWindow
from dataflow.ui.pages import PAGES
from dataflow.ui.startup import StartupScreen


def test_launch_keeps_loading_screen_visible_until_workspace_opens(
    qapp, qtbot, monkeypatch, tmp_path
):
    from PySide6.QtCore import QStandardPaths

    monkeypatch.setattr(QStandardPaths, "writableLocation", lambda _location: str(tmp_path))
    screens = []

    def recover_catalog(store):
        splash = next(
            widget for widget in qapp.topLevelWidgets() if isinstance(widget, StartupScreen)
        )
        assert splash.isVisible()
        assert splash.status.text() == "Opening workspace…"
        qtbot.mouseClick(splash, Qt.MouseButton.LeftButton)
        assert splash.isVisible()
        screens.append(splash)
        return 0, []

    def check_handoff(_app):
        assert len(screens) == 1
        assert screens[0].isVisible()
        qtbot.waitUntil(lambda: not screens[0].isVisible())
        window = next(
            widget for widget in qapp.topLevelWidgets()
            if isinstance(widget, MainWindow) and widget.isVisible()
        )
        qtbot.addWidget(window)
        assert window.isVisible()
        assert window.windowHandle().isExposed()
        return 0

    monkeypatch.setattr(recovery, "recover_catalog", recover_catalog)
    monkeypatch.setattr(QApplication, "exec", check_handoff)
    assert main([]) == 0


def test_window_starts(qtbot, tmp_path):
    window = MainWindow(ProjectStore(tmp_path / "catalog.sqlite"), tmp_path / "projects")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(window.isVisible)
    assert window.windowTitle() == "DataFlow"
    assert window.findChild(QLabel, "appTitle").text() == "DataFlow"
    assert window.statusBar().currentMessage() == f"DataFlow {__version__}"
    assert window.current_page == "overview"


def test_startup_dropdowns_do_not_request_precise_resize_timers(qtbot, tmp_path):
    window = MainWindow(ProjectStore(tmp_path / "catalog.sqlite"), tmp_path / "projects")
    qtbot.addWidget(window)
    dispatcher = QAbstractEventDispatcher.instance()
    for combo in window.findChildren(QComboBox):
        for child in combo.findChildren(QObject):
            assert not any(
                timer.interval == 20 and timer.timerType == Qt.TimerType.PreciseTimer
                for timer in dispatcher.registeredTimers(child)
            ), combo.objectName()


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
    ],
)
def test_overview_actions(qtbot, window, button_name, target):
    button = window.findChild(QPushButton, button_name)
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert window.current_page == target
    assert window._buttons[target].isChecked()


def test_profile_project_link(qtbot, window):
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


@pytest.mark.parametrize("page", ["reports", "pipelines"])
@pytest.mark.parametrize("size", [(940, 620), (1440, 920)])
def test_breadcrumb_fits_window(qtbot, window, page, size):
    project = window.store.create_project("Long project name " * 5, "", window.default_workspace)
    window.set_active_project(project)
    window.resize(*size)
    window.navigate(page)
    crumb = window.page_title
    qtbot.waitUntil(lambda: crumb.width() >= crumb.sizeHint().width())
    assert crumb.fontMetrics().horizontalAdvance(crumb.text()) <= crumb.contentsRect().width()
    assert crumb.fontMetrics().height() <= crumb.contentsRect().height()
    assert crumb.geometry().right() < crumb.parentWidget().contentsRect().right()
    assert crumb.toolTip() == PAGES[page].title
