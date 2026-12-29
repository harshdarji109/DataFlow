"""File and folder automation panel extracted from SchedulePage."""

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.storage.triggers import FileTrigger, TriggerStore, source_slots
from dataflow.ui.data_widgets import data_table, fill_table
from dataflow.ui.pages import card, fields, label, make_button


class TriggerPanel:
    """Manage file and folder trigger widgets and interactions for SchedulePage."""

    def __init__(self, page):
        self.page = page
        self.card = card()
        form = QVBoxLayout(self.card)
        form.setContentsMargins(20, 20, 20, 20)
        form.addWidget(label("File and folder automation", "sectionHeading"))
        self.trigger_version = QComboBox()
        self.trigger_source = QComboBox()
        form.addLayout(
            fields(
                ("Saved version", self.trigger_version),
                ("Incoming source slot", self.trigger_source),
            )
        )
        self.trigger_kind = QComboBox()
        self.trigger_kind.addItems(("File", "Folder"))
        self.trigger_path = QLineEdit()
        self.trigger_pattern = QLineEdit("*.csv")
        form.addLayout(
            fields(
                ("Watch", self.trigger_kind),
                ("File or folder path", self.trigger_path),
                ("Filename pattern (folder)", self.trigger_pattern),
            )
        )
        self.trigger_browse = make_button("Browse", "triggerBrowse", self.browse_trigger)
        form.addWidget(self.trigger_browse)
        self.stable = QSpinBox()
        self.stable.setRange(2, 3600)
        self.stable.setValue(5)
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(1)
        self.backoff = QSpinBox()
        self.backoff.setRange(1, 3600)
        self.backoff.setValue(30)
        form.addLayout(
            fields(
                ("Stable seconds", self.stable),
                ("Retry attempts", self.retries),
                ("Initial backoff seconds", self.backoff),
            )
        )
        self.trigger_report = QComboBox()
        for name, value in (("No report", ""), ("HTML", "html"), ("PDF", "pdf")):
            self.trigger_report.addItem(name, value)
        self.notify = QCheckBox("Show execution notices")
        self.notify.setChecked(True)
        form.addLayout(fields(("Report after success", self.trigger_report)))
        form.addWidget(self.notify)
        form.addWidget(
            label(
                "The selected source slot is replaced only for this automation run. Incoming data is snapshotted after stability checks.",
                "cardText",
                True,
            )
        )
        self.trigger_add = make_button(
            "Save file trigger", "saveFileTrigger", self.add_trigger, primary=True
        )
        form.addWidget(self.trigger_add)
        self.trigger_selection = QComboBox()
        row = QHBoxLayout()
        self.trigger_enable = make_button(
            "Enable", "enableFileTrigger", lambda: self.enable_trigger(True)
        )
        self.trigger_disable = make_button(
            "Disable", "disableFileTrigger", lambda: self.enable_trigger(False)
        )
        for widget in (self.trigger_selection, self.trigger_enable, self.trigger_disable):
            row.addWidget(widget)
        form.addLayout(row)
        self.trigger_table = data_table("triggerTable", 150)
        self.attempt_table = data_table("triggerAttempts", 230)
        form.addWidget(self.trigger_table)
        form.addWidget(label("File processing and attempt history", "sectionHeading"))
        form.addWidget(self.attempt_table)

        self.trigger_version.currentIndexChanged.connect(self.update_slots)
        self.trigger_source.currentIndexChanged.connect(page.update_controls)
        self.trigger_selection.currentIndexChanged.connect(page.update_controls)
        self.trigger_kind.currentIndexChanged.connect(page.update_controls)

    def reset_combos(self):
        self.trigger_version.blockSignals(True)
        self.trigger_selection.blockSignals(True)
        self.trigger_version.clear()
        self.trigger_version.addItem("Choose a saved version", None)
        self.trigger_selection.clear()
        self.trigger_selection.addItem("Choose a trigger", None)

    def populate(self, versions, names, local_time_fn):
        for version in versions:
            self.trigger_version.addItem(names[version.version_id], version.version_id)
        trigger_store = TriggerStore(self.page.project)
        triggers = trigger_store.list()
        for trigger in triggers:
            self.trigger_selection.addItem(
                f"{names.get(trigger.version_id, trigger.version_id)} - {trigger.trigger_id[:8]}",
                trigger.trigger_id,
            )
        fill_table(
            self.trigger_table,
            ("Version", "Path", "Pattern", "Stable seconds", "Retries", "Enabled"),
            [
                (
                    names.get(t.version_id, t.version_id),
                    t.path,
                    t.pattern if t.folder else "-",
                    t.stable_seconds,
                    t.retries,
                    "Yes" if t.enabled else "No",
                )
                for t in triggers
            ],
        )
        fill_table(
            self.attempt_table,
            (
                "File",
                "Event status",
                "Attempt",
                "Attempt status",
                "Run",
                "Detail",
                "Next time",
            ),
            [
                (
                    e["path"],
                    e["status"],
                    e["number"],
                    e["attempt_status"],
                    e["run_id"],
                    e["attempt_detail"] or e["detail"],
                    local_time_fn(e["next_at"]),
                )
                for e in trigger_store.history()
            ],
        )
        return triggers

    def clear_tables(self):
        fill_table(self.trigger_table, (), ())
        fill_table(self.attempt_table, (), ())

    def restore_selection(self, previous_version, selected_trigger):
        self.trigger_version.setCurrentIndex(
            max(0, self.trigger_version.findData(previous_version))
        )
        self.trigger_selection.setCurrentIndex(
            max(0, self.trigger_selection.findData(selected_trigger))
        )
        self.trigger_version.blockSignals(False)
        self.trigger_selection.blockSignals(False)
        self.update_slots()

    def update_slots(self):
        selected = self.trigger_source.currentData()
        self.trigger_source.clear()
        self.trigger_source.addItem("Choose source", None)
        version = self.trigger_version.currentData()
        if self.page.project and version:
            try:
                for source in source_slots(
                    self.page.project, version, version in self.page.workflow_ids
                ):
                    self.trigger_source.addItem(source.title, source.source_id)
            except (ValueError, RuntimeError) as exc:
                self.page.notice.setText(str(exc))
        self.trigger_source.setCurrentIndex(max(0, self.trigger_source.findData(selected)))
        self.page.update_controls()

    def browse_trigger(self):
        if self.trigger_kind.currentIndex() == 1:
            path = QFileDialog.getExistingDirectory(
                self.page, "Watch folder", self.trigger_path.text()
            )
        else:
            path, _ = QFileDialog.getOpenFileName(
                self.page, "Watch file", self.trigger_path.text()
            )
        if path:
            self.trigger_path.setText(path)

    def add_trigger(self):
        try:
            version = self.trigger_version.currentData()
            trigger = FileTrigger(
                version,
                self.trigger_source.currentData(),
                self.trigger_path.text(),
                workflow=version in self.page.workflow_ids,
                folder=self.trigger_kind.currentIndex() == 1,
                pattern=self.trigger_pattern.text(),
                stable_seconds=self.stable.value(),
                retries=self.retries.value(),
                backoff_seconds=self.backoff.value(),
                report=self.trigger_report.currentData(),
                notify=self.notify.isChecked(),
            )
            TriggerStore(self.page.project).save(trigger)
            self.page.refresh_sources()
            self.page.notice.setText(
                "File trigger saved. Stable revisions will be processed automatically."
            )
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.page.notice.setText(str(exc))

    def enable_trigger(self, enabled):
        try:
            TriggerStore(self.page.project).set_enabled(
                self.trigger_selection.currentData(), enabled
            )
            self.page.refresh_sources()
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.page.notice.setText(str(exc))

    def update_controls(self, enabled, triggers):
        for widget in (
            self.trigger_version,
            self.trigger_source,
            self.trigger_kind,
            self.trigger_path,
            self.trigger_browse,
            self.stable,
            self.retries,
            self.backoff,
            self.trigger_report,
            self.notify,
            self.trigger_selection,
        ):
            widget.setEnabled(enabled)
        self.trigger_pattern.setEnabled(enabled and self.trigger_kind.currentIndex() == 1)
        self.trigger_add.setEnabled(enabled and self.trigger_source.currentData() is not None)
        trigger = next(
            (t for t in triggers if t.trigger_id == self.trigger_selection.currentData()), None
        )
        self.trigger_enable.setEnabled(enabled and trigger is not None and not trigger.enabled)
        self.trigger_disable.setEnabled(enabled and trigger is not None and trigger.enabled)
