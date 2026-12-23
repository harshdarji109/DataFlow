"""Create, open, edit, archive and restore local projects."""

import sqlite3
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from dataflow.storage.metadata import ProjectError, validate_project_fields
from dataflow.ui.pages import PAGES, Page, card, icon_tile, label

OPERATION_ERRORS = (ProjectError, OSError, sqlite3.Error)


def _button(text, name, callback, *, primary=False):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setProperty("role", "primary" if primary else "secondary")
    button.setMinimumHeight(36)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback)
    return button


def _status(project, active_id):
    if not project.available:
        return "Unavailable"
    if project.archived:
        return "Archived"
    return "Open" if project.project_id == active_id else "Available"


def _date(value):
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y")
    except ValueError:
        return "—"


class ProjectDialog(QDialog):
    """Validate input and retain the form if a persistence operation fails."""

    def __init__(self, store, default_folder, project=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.project = project
        self.saved_project = None
        self.setWindowTitle("Edit project" if project else "New project")
        self.setObjectName("projectDialog")
        self.setMinimumWidth(510)
        self.resize(590, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)
        layout.addWidget(label("Edit project" if project else "Create a project", "emptyHeading"))
        layout.addWidget(
            label("Project metadata is saved locally in its workspace.", "cardText", True)
        )
        form = QFormLayout()
        form.setSpacing(12)

        self.name_input = QLineEdit(project.name if project else "")
        self.name_input.setObjectName("projectNameInput")
        self.name_input.setPlaceholderText("e.g. Monthly sales")
        self.name_input.setMaxLength(100)
        form.addRow("Name", self.name_input)

        self.description_input = QTextEdit()
        self.description_input.setObjectName("projectDescriptionInput")
        self.description_input.setAcceptRichText(False)
        self.description_input.setPlaceholderText("Optional description")
        self.description_input.setFixedHeight(96)
        self.description_input.setPlainText(project.description if project else "")
        form.addRow("Description", self.description_input)

        self.folder_input = QLineEdit(str(project.workspace if project else default_folder))
        self.folder_input.setObjectName("projectFolderInput")
        self.folder_input.setReadOnly(project is not None)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_input, 1)
        if project is None:
            folder_row.addWidget(_button("Browse…", "browseFolderButton", self._browse))
        form.addRow("Workspace" if project else "Parent folder", folder_row)
        layout.addLayout(form)
        if project is None:
            layout.addWidget(
                label("DataFlow creates a separate project folder inside this location.",
                      "cardText", True)
            )
        self.error_label = label("", "formError", True)
        self.error_label.setObjectName("projectFormError")
        self.error_label.hide()
        layout.addWidget(self.error_label)
        layout.addStretch()

        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(_button("Cancel", "cancelProjectButton", self.reject))
        save = _button(
            "Save changes" if project else "Create project",
            "saveProjectButton",
            self._save,
            primary=True,
        )
        save.setDefault(True)
        actions.addWidget(save)
        layout.addLayout(actions)
        self.name_input.setFocus()

    def _browse(self):
        initial = Path(self.folder_input.text()).expanduser()
        start = str(initial if initial.is_dir() else Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Choose project parent folder", start)
        if folder:
            self.folder_input.setText(folder)

    def _save(self):
        try:
            name, description = validate_project_fields(
                self.name_input.text(), self.description_input.toPlainText()
            )
            if self.project:
                self.saved_project = self.store.update_project(
                    self.project.project_id, name, description
                )
            else:
                parent = self.folder_input.text().strip()
                if not parent:
                    raise ProjectError("Choose a parent folder for the new project.")
                if not Path(parent).expanduser().is_absolute():
                    raise ProjectError("Enter an absolute folder path or select Browse.")
                self.saved_project = self.store.create_project(name, description, parent)
        except OPERATION_ERRORS as exc:
            self.error_label.setText(str(exc))
            self.error_label.show()
            return
        self.accept()


class ProjectsPage(Page):
    """A real project list backed exclusively by the local project store."""

    def __init__(self, store, default_folder, navigate, on_project_changed):
        super().__init__(PAGES["projects"])
        self.setObjectName("projectsPage")
        self.store = store
        self.default_folder = default_folder
        self.navigate = navigate
        self.on_project_changed = on_project_changed
        self.projects = []
        self.active_id = None

        top = QHBoxLayout()
        self.count_label = label("", "sectionHeading")
        top.addWidget(self.count_label)
        top.addStretch()
        top.addWidget(_button("Open existing…", "openExistingButton", self._open_existing))
        top.addWidget(_button("New project", "newProjectButton", self._new_project, primary=True))
        self.content.addLayout(top)

        listing = card()
        listing_layout = QVBoxLayout(listing)
        listing_layout.setContentsMargins(18, 16, 18, 16)
        listing_layout.setSpacing(14)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setObjectName("projectSearch")
        self.search.setPlaceholderText("Search projects")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._populate)
        filters.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setObjectName("projectFilter")
        self.filter.addItems(["All projects", "Available", "Archived", "Unavailable"])
        self.filter.currentIndexChanged.connect(self._populate)
        filters.addWidget(self.filter)
        listing_layout.addLayout(filters)

        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setContentsMargins(10, 22, 10, 22)
        empty_layout.setSpacing(10)
        empty_layout.addWidget(icon_tile("projects", 54), alignment=Qt.AlignmentFlag.AlignHCenter)
        self.empty_title = label("No projects yet", "emptyHeading")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_title)
        self.empty_detail = label(
            "Create your first project or open an existing DataFlow workspace.", "cardText", True
        )
        self.empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_detail)
        listing_layout.addWidget(self.empty)

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("projectTable")
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["Project name", "Status", "Last updated"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(230)
        self.table.setMaximumHeight(310)
        self.table.itemSelectionChanged.connect(self._update_selection)
        self.table.cellDoubleClicked.connect(lambda *_: self._open_selected())
        listing_layout.addWidget(self.table)
        work_area = QHBoxLayout()
        work_area.setSpacing(16)
        work_area.addWidget(listing, 2)

        self.details = card()
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(20, 18, 20, 18)
        detail_layout.setSpacing(10)
        detail_layout.addWidget(label("Project details", "sectionHeading"))
        self.selected_title = label("", "cardHeading", True)
        detail_layout.addWidget(self.selected_title)
        self.selected_description = label("", "cardText", True)
        detail_layout.addWidget(self.selected_description)
        self.selected_location = QLineEdit()
        self.selected_location.setObjectName("projectLocation")
        self.selected_location.setReadOnly(True)
        self.selected_location.setAccessibleName("Selected project workspace path")
        detail_layout.addWidget(self.selected_location)
        self.selection_notice = label("", "cardText", True)
        detail_layout.addWidget(self.selection_notice)
        row = QVBoxLayout()
        self.open_button = _button("Open", "openProjectButton", self._open_selected, primary=True)
        self.edit_button = _button("Edit", "editProjectButton", self._edit_selected)
        self.archive_button = _button("Archive", "archiveProjectButton", self._archive_selected)
        self.close_button = _button("Close project", "closeProjectButton", self._close_selected)
        for button in (self.open_button, self.edit_button, self.archive_button, self.close_button):
            row.addWidget(button)
        detail_layout.addLayout(row)
        detail_layout.addStretch()
        work_area.addWidget(self.details, 1)
        self.content.addLayout(work_area)
        self.content.addStretch()

    def refresh(self, *, selected_id=None):
        if selected_id is None:
            previous = self._selected()
            selected_id = previous.project_id if previous else None
        self.projects = self.store.list_projects()
        active = self.store.active_project()
        self.active_id = active.project_id if active else None
        self.on_project_changed(active)
        self.count_label.setText(f"Projects ({len(self.projects)})")
        self._populate(selected_id=selected_id)

    def _populate(self, *_args, selected_id=None):
        selected = self._selected()
        selected_id = selected_id or (selected.project_id if selected else self.active_id)
        query = self.search.text().strip().casefold()
        selection = self.filter.currentText()
        visible = []
        for project in self.projects:
            if query and query not in f"{project.name} {project.description}".casefold():
                continue
            if selection == "Available" and (project.archived or not project.available):
                continue
            if selection == "Archived" and (not project.archived or not project.available):
                continue
            if selection == "Unavailable" and project.available:
                continue
            visible.append(project)
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(visible))
        self.table.clearSelection()
        selected_row = None
        for row, project in enumerate(visible):
            for col, value in enumerate(
                (project.name, _status(project, self.active_id), _date(project.updated_at))
            ):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, project.project_id)
                cell.setToolTip(value)
                self.table.setItem(row, col, cell)
            if project.project_id == selected_id:
                selected_row = row
        if selected_row is not None:
            self.table.selectRow(selected_row)
        elif visible:
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self.table.setVisible(bool(visible))
        self.empty.setVisible(not visible)
        if not visible:
            self.empty_title.setText("No matching projects" if self.projects else "No projects yet")
            self.empty_detail.setText(
                "Change the search or filter to find a project."
                if self.projects
                else "Create your first project or open an existing DataFlow workspace."
            )
        self._update_selection()

    def _selected(self):
        rows = self.table.selectedItems()
        if not rows:
            return None
        project_id = rows[0].data(Qt.ItemDataRole.UserRole)
        return next((p for p in self.projects if p.project_id == project_id), None)

    def _update_selection(self):
        project = self._selected()
        self.details.setVisible(project is not None)
        if project is None:
            return
        self.selected_title.setText(project.name)
        self.selected_description.setText(project.description or "No description provided.")
        self.selected_location.setText(str(project.workspace))
        self.selection_notice.setText(project.error or _status(project, self.active_id))
        available = project.available
        is_open = project.project_id == self.active_id
        self.open_button.setEnabled(available and not project.archived and not is_open)
        self.edit_button.setEnabled(available and not project.archived)
        self.archive_button.setText("Restore" if project.archived else "Archive")
        self.archive_button.setEnabled(available)
        self.close_button.setEnabled(is_open)

    def _error(self, exc):
        QMessageBox.warning(self, "Project operation failed", str(exc))

    def _new_project(self):
        dialog = ProjectDialog(self.store, self.default_folder, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.search.clear()
            self.filter.setCurrentIndex(0)
            self.refresh(selected_id=dialog.saved_project.project_id)

    def _open_existing(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open existing DataFlow project", str(self.default_folder),
            "DataFlow project (project.sqlite)"
        )
        if not filename:
            return
        try:
            project = self.store.register_existing(filename)
            if not project.archived:
                self.store.activate(project.project_id)
            self.search.clear()
            self.filter.setCurrentIndex(0)
            self.refresh(selected_id=project.project_id)
        except OPERATION_ERRORS as exc:
            self._error(exc)

    def _open_selected(self):
        project = self._selected()
        if project is None or project.archived or not project.available:
            return
        try:
            self.store.activate(project.project_id)
            self.refresh(selected_id=project.project_id)
        except OPERATION_ERRORS as exc:
            self._error(exc)

    def _edit_selected(self):
        project = self._selected()
        if project is None or project.archived or not project.available:
            return
        dialog = ProjectDialog(self.store, self.default_folder, project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh(selected_id=project.project_id)

    def _archive_selected(self):
        project = self._selected()
        if project is None or not project.available:
            return
        if not project.archived:
            answer = QMessageBox.question(
                self, "Archive project",
                f"Archive '{project.name}'? The workspace and its files will be kept. "
                "You can restore it at any time.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.store.set_archived(project.project_id, not project.archived)
            self.refresh(selected_id=project.project_id)
        except OPERATION_ERRORS as exc:
            self._error(exc)

    def _close_selected(self):
        project = self._selected()
        if project and project.project_id == self.active_id:
            try:
                self.store.close_project()
                self.refresh(selected_id=project.project_id)
            except OPERATION_ERRORS as exc:
                self._error(exc)

