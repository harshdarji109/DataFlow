"""App-lifetime scheduler with project-safe, immutable-version targets."""

from datetime import UTC, datetime

from PySide6.QtCore import QDateTime, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
)

from dataflow.engine.scheduler import eligible, poll_projects
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.triggers import FileTrigger, TriggerStore, source_slots
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


def local_time(text):
    return datetime.fromisoformat(text).astimezone().strftime("%Y-%m-%d %H:%M:%S")


class SchedulePage(DataPage):
    def __init__(self, catalog, other_busy, changed):
        super().__init__(PAGES["schedules"])
        self.catalog = catalog
        self.other_busy = other_busy
        self.changed = changed
        self.versions = []
        self.schedules = []
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(label("Schedule a saved pipeline version", "sectionHeading"))
        self.version = QComboBox()
        self.when = QDateTimeEdit(QDateTime.currentDateTime().addSecs(60))
        self.when.setCalendarPopup(True)
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.interval = QSpinBox()
        self.interval.setRange(0, 525600)
        self.interval.setSpecialValueText("Once")
        self.interval.setSuffix(" min")
        layout.addLayout(
            fields(
                ("Pipeline version", self.version),
                ("Start (local time)", self.when),
                ("Repeat interval", self.interval),
            )
        )
        layout.addWidget(
            label(
                "DataFlow or its headless worker must be running. Missed repeating intervals coalesce into one run. Work waits for other project executions.",
                "cardText",
                True,
            )
        )
        self.report_format = QComboBox()
        self.report_format.addItem("No report", "")
        self.report_format.addItem("HTML report", "html")
        self.report_format.addItem("PDF report", "pdf")
        layout.addLayout(fields(("After successful run", self.report_format)))
        self.add = make_button("Save schedule", "saveSchedule", self._add, primary=True)
        layout.addWidget(self.add)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        tabs = QTabWidget()
        tabs.setAccessibleName("Schedules and history")
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        self.selection = QComboBox()
        row = QHBoxLayout()
        row.addWidget(self.selection, 1)
        self.enable = make_button("Enable", "enableSchedule", lambda: self._enable(True))
        self.disable = make_button("Disable", "disableSchedule", lambda: self._enable(False))
        row.addWidget(self.enable)
        row.addWidget(self.disable)
        layout.addLayout(row)
        self.table = data_table("scheduleTable", 200)
        layout.addWidget(self.table)
        tabs.addTab(panel, "Saved schedules")
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        self.history = data_table("scheduleHistory", 210)
        layout.addWidget(self.history)
        tabs.addTab(panel, "Execution history")
        self.content.addWidget(tabs)
        trigger_panel = card()
        form = QVBoxLayout(trigger_panel)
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
        self.trigger_browse = make_button("Browse", "triggerBrowse", self._browse_trigger)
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
            "Save file trigger", "saveFileTrigger", self._add_trigger, primary=True
        )
        form.addWidget(self.trigger_add)
        self.trigger_selection = QComboBox()
        row = QHBoxLayout()
        self.trigger_enable = make_button(
            "Enable", "enableFileTrigger", lambda: self._enable_trigger(True)
        )
        self.trigger_disable = make_button(
            "Disable", "disableFileTrigger", lambda: self._enable_trigger(False)
        )
        for widget in (self.trigger_selection, self.trigger_enable, self.trigger_disable):
            row.addWidget(widget)
        form.addLayout(row)
        self.trigger_table = data_table("triggerTable", 150)
        self.attempt_table = data_table("triggerAttempts", 230)
        form.addWidget(self.trigger_table)
        form.addWidget(label("File processing and attempt history", "sectionHeading"))
        form.addWidget(self.attempt_table)
        self.content.addWidget(trigger_panel)
        self.content.addStretch()
        self.trigger_version.currentIndexChanged.connect(self._trigger_slots)
        self.trigger_source.currentIndexChanged.connect(self.update_controls)
        self.trigger_selection.currentIndexChanged.connect(self.update_controls)
        self.trigger_kind.currentIndexChanged.connect(self.update_controls)
        self.version.currentIndexChanged.connect(self.update_controls)
        self.selection.currentIndexChanged.connect(self.update_controls)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.refresh_sources()

    def refresh_sources(self):
        if self.busy:
            return
        previous, selected = self.version.currentData(), self.selection.currentData()
        previous_trigger, selected_trigger = (
            self.trigger_version.currentData(),
            self.trigger_selection.currentData(),
        )
        self.trigger_version.blockSignals(True)
        self.trigger_selection.blockSignals(True)
        self.trigger_version.clear()
        self.trigger_version.addItem("Choose a saved version", None)
        self.trigger_selection.clear()
        self.trigger_selection.addItem("Choose a trigger", None)
        self.triggers = []
        self.version.blockSignals(True)
        self.selection.blockSignals(True)
        self.version.clear()
        self.version.addItem("Choose a saved version", None)
        self.selection.clear()
        self.selection.addItem("Choose a schedule", None)
        self.versions = []
        self.schedules = []
        try:
            if self.project:
                self.versions = PipelineStore(self.project).list_versions()
                workflow_versions = WorkflowStore(self.project).list_versions()
                self.versions.extend(workflow_versions)
                self.workflow_ids = {v.version_id for v in workflow_versions}
                store = ScheduleStore(self.project)
                workflow_store = ScheduleStore(self.project, workflow=True)
                self.schedules = store.list() + workflow_store.list()
                self.workflow_schedules = {s.schedule_id for s in workflow_store.list()}
                names = {v.version_id: f"{v.name} v{v.version_no}" for v in self.versions}
                for version in self.versions:
                    self.version.addItem(names[version.version_id], version.version_id)
                    self.trigger_version.addItem(names[version.version_id], version.version_id)
                for s in self.schedules:
                    self.selection.addItem(
                        f"{names.get(s.version_id, s.version_id)} · {s.schedule_id[:8]}",
                        s.schedule_id,
                    )
                fill_table(
                    self.table,
                    ("Pipeline", "Next local time", "Interval", "Enabled", "ID"),
                    [
                        (
                            names.get(s.version_id, s.version_id),
                            local_time(s.next_at),
                            f"{s.interval_minutes} min" if s.interval_minutes else "Once",
                            "Yes" if s.enabled else "No",
                            s.schedule_id[:8],
                        )
                        for s in self.schedules
                    ],
                )
                fill_table(
                    self.history,
                    ("Started (local)", "Status", "Run ID", "Detail", "Schedule ID", "Due (local)"),
                    [
                        (local_time(start), status, run, detail, sid[:8], local_time(due))
                        for start, status, run, detail, sid, due in sorted(
                            store.history() + workflow_store.history(),
                            reverse=True,
                            key=lambda r: r[0],
                        )
                    ],
                )
                trigger_store = TriggerStore(self.project)
                self.triggers = trigger_store.list()
                for trigger in self.triggers:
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
                        for t in self.triggers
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
                            local_time(e["next_at"]),
                        )
                        for e in trigger_store.history()
                    ],
                )
            else:
                fill_table(self.trigger_table, (), ())
                fill_table(self.attempt_table, (), ())
                fill_table(self.table, (), ())
                fill_table(self.history, (), ())
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))
        finally:
            self.version.setCurrentIndex(max(0, self.version.findData(previous)))
            self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
            self.version.blockSignals(False)
            self.selection.blockSignals(False)
            self.trigger_version.setCurrentIndex(
                max(0, self.trigger_version.findData(previous_trigger))
            )
            self.trigger_selection.setCurrentIndex(
                max(0, self.trigger_selection.findData(selected_trigger))
            )
            self.trigger_version.blockSignals(False)
            self.trigger_selection.blockSignals(False)
            self._trigger_slots()
        self.update_controls()

    def _add(self):
        try:
            start = datetime.fromtimestamp(self.when.dateTime().toSecsSinceEpoch(), UTC)
            ScheduleStore(
                self.project, workflow=self.version.currentData() in self.workflow_ids
            ).save(
                self.version.currentData(),
                start,
                self.interval.value(),
                report_format=self.report_format.currentData(),
            )
            self.refresh_sources()
            self.notice.setText(
                "Schedule saved. Run DataFlow or the headless worker to execute it."
            )
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def _enable(self, enabled):
        try:
            ScheduleStore(
                self.project, workflow=self.selection.currentData() in self.workflow_schedules
            ).set_enabled(self.selection.currentData(), enabled)
            self.refresh_sources()
            self.notice.setText("Schedule updated.")
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def _trigger_slots(self):
        selected = self.trigger_source.currentData()
        self.trigger_source.clear()
        self.trigger_source.addItem("Choose source", None)
        version = self.trigger_version.currentData()
        if self.project and version:
            try:
                for source in source_slots(self.project, version, version in self.workflow_ids):
                    self.trigger_source.addItem(source.title, source.source_id)
            except (ValueError, RuntimeError) as exc:
                self.notice.setText(str(exc))
        self.trigger_source.setCurrentIndex(max(0, self.trigger_source.findData(selected)))
        self.update_controls()

    def _browse_trigger(self):
        if self.trigger_kind.currentIndex() == 1:
            path = QFileDialog.getExistingDirectory(self, "Watch folder", self.trigger_path.text())
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Watch file", self.trigger_path.text())
        if path:
            self.trigger_path.setText(path)

    def _add_trigger(self):
        try:
            version = self.trigger_version.currentData()
            trigger = FileTrigger(
                version,
                self.trigger_source.currentData(),
                self.trigger_path.text(),
                workflow=version in self.workflow_ids,
                folder=self.trigger_kind.currentIndex() == 1,
                pattern=self.trigger_pattern.text(),
                stable_seconds=self.stable.value(),
                retries=self.retries.value(),
                backoff_seconds=self.backoff.value(),
                report=self.trigger_report.currentData(),
                notify=self.notify.isChecked(),
            )
            TriggerStore(self.project).save(trigger)
            self.refresh_sources()
            self.notice.setText(
                "File trigger saved. Stable revisions will be processed automatically."
            )
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def _enable_trigger(self, enabled):
        try:
            TriggerStore(self.project).set_enabled(self.trigger_selection.currentData(), enabled)
            self.refresh_sources()
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def poll(self):
        if self.busy or self.other_busy() or QApplication.activeModalWidget():
            return
        try:
            now = datetime.now(UTC)
            projects = [
                p
                for p in self.catalog.list_projects()
                if p.available and not p.archived and eligible(p, now)
            ]
        except Exception as exc:  # noqa: BLE001 - scheduler polling boundary
            self.notice.setText(f"Scheduler could not check projects: {exc}")
            return
        if not projects:
            return

        self._did_run = False
        self._show_notification = False
        previous_notice = self.notice.text()

        def ready(outcome):
            self.notice.setText(previous_notice)
            if outcome:
                name, result = outcome
                self._did_run = True
                self._show_notification = len(result) < 4 or result[3]
                if not self._show_notification:
                    return
                self.notice.setText(
                    f"Scheduled run for {name}: {result[0]}"
                    + (f" - {result[2]}" if result[2] else "")
                )

        self.run_task(lambda: poll_projects(projects, now), ready, "Checking automation...")
        self.changed(False, False, False)
        self.task.finished.connect(self._finished_schedule)

    def _finished_schedule(self):
        if self._did_run:
            self.refresh_sources()
        self.changed(True, self._show_notification, self._did_run)

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for w in (self.version, self.when, self.interval, self.selection, self.report_format):
            w.setEnabled(enabled)
        self.add.setEnabled(enabled and self.version.currentData() is not None)
        selected = next(
            (s for s in self.schedules if s.schedule_id == self.selection.currentData()), None
        )
        self.enable.setEnabled(enabled and selected is not None and not selected.enabled)
        self.disable.setEnabled(enabled and selected is not None and selected.enabled)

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
            (t for t in self.triggers if t.trigger_id == self.trigger_selection.currentData()), None
        )
        self.trigger_enable.setEnabled(enabled and trigger is not None and not trigger.enabled)
        self.trigger_disable.setEnabled(enabled and trigger is not None and trigger.enabled)
