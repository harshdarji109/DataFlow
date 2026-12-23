"""End-to-end UI and persistence checkpoints for Stage B."""


from openpyxl import Workbook
from PySide6.QtCore import Qt

from dataflow.storage.metadata import ProjectStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


def click_and_wait(qtbot, button, page):
    assert button.isEnabled()
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)


def test_stage_b_saved_source_profile_and_reopen(qtbot, tmp_path):
    source_path = tmp_path / "attendance.csv"
    source_path.write_text("ID,Date,Status\n001,01/02/2026,Present\n002,15/02/2026,\n001,01/02/2026,Present\n", encoding="utf-8")
    original = source_path.read_bytes()
    store = ProjectStore(tmp_path / "catalog.sqlite")
    project = store.create_project("Attendance", "", tmp_path / "projects")
    window = MainWindow(store, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.navigate("import")
    page = window._pages["import"]
    page.path.setText(str(source_path))
    click_and_wait(qtbot, page.preview_button, page)
    assert page.table.rowCount() == 3
    assert page.table.item(0, 0).text() == "001"
    assert "ID: Text" in page.types.text()
    click_and_wait(qtbot, page.save_button, page)
    assert len(SourceStore(project).list_sources()) == 1
    window.navigate("profile")
    profile = window._pages["profile"]
    click_and_wait(qtbot, profile.scan, profile)
    assert profile.report.row_count == 3
    assert profile.report.duplicate_rows == 1
    assert profile.report.columns[1].invalid == 2
    profile.columns.selectRow(1)
    assert profile.examples.rowCount() > 0
    profile.kind.setCurrentText("Date")
    profile.date_format.setCurrentIndex(profile.date_format.findData("%d/%m/%Y"))
    click_and_wait(qtbot, profile.save_type, profile)
    assert profile.report.columns[1].invalid == 0
    assert source_path.read_bytes() == original
    window.close()

    reopened = MainWindow(ProjectStore(store.catalog_path), tmp_path)
    qtbot.addWidget(reopened)
    reopened.show()
    reopened.navigate("profile")
    profile = reopened._pages["profile"]
    click_and_wait(qtbot, profile.scan, profile)
    assert profile.report.columns[1].invalid == 0
    assert profile.overrides["Date"]["date_format"] == "%d/%m/%Y"
    source_path.write_text("ID,Date,Status\n003,2026-12-01,Present\n", encoding="utf-8")
    click_and_wait(qtbot, profile.scan, profile)
    assert profile.report is None
    assert "changed" in profile.notice.text()
    moved = tmp_path / "relocated.csv"
    source_path.rename(moved)
    reopened.navigate("import")
    page = reopened._pages["import"]
    page.sources.setCurrentIndex(1)
    page.path.setText(str(moved))
    click_and_wait(qtbot, page.preview_button, page)
    click_and_wait(qtbot, page.save_button, page)
    assert SourceStore(project).list_sources()[0].path == moved
    assert len(SourceStore(project).list_sources()) == 1
    second = store.create_project("Second", "", tmp_path / "projects")
    reopened.navigate("profile")
    assert profile.selection.count() == 1
    assert not profile.scan.isEnabled()
    assert not SourceStore(second).list_sources()


def test_excel_sheet_preview_ui(qtbot, tmp_path):
    path = tmp_path / "sample.xlsx"
    workbook = Workbook()
    workbook.active.title = "Summary"
    workbook.active.append(["Count"])
    workbook.active.append([1])
    other = workbook.create_sheet("Sales")
    other.append(["ID", "Price"])
    other.append(["0001", 500])
    workbook.save(path)
    workbook.close()
    store = ProjectStore(tmp_path / "catalog.sqlite")
    project = store.create_project("Excel", "", tmp_path / "projects")
    window = MainWindow(store, tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.navigate("import")
    page = window._pages["import"]
    page.path.setText(str(path))
    click_and_wait(qtbot, page.load_sheets, page)
    assert page.sheet.count() == 2
    page.sheet.setCurrentText("Sales")
    click_and_wait(qtbot, page.preview_button, page)
    assert page.table.item(0, 0).text() == "0001"
    click_and_wait(qtbot, page.save_button, page)
    assert SourceStore(project).list_sources()[0].options.sheet == "Sales"


def test_empty_project_disabled(qtbot, tmp_path):
    window = MainWindow(ProjectStore(tmp_path / "catalog.sqlite"), tmp_path)
    qtbot.addWidget(window)
    window.navigate("import")
    assert not window._pages["import"].browse.isEnabled()
    window.navigate("profile")
    assert not window._pages["profile"].scan.isEnabled()
