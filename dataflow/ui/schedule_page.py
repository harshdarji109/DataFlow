"""App-lifetime scheduler with project-safe, immutable-version targets."""

import sqlite3
from datetime import UTC, datetime

from PySide6.QtCore import QDateTime, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateTimeEdit,
    QHBoxLayout,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
)

from dataflow.engine.scheduler import eligible, poll_projects_deferred
from dataflow.reports.scheduled_report import scheduled_report
from dataflow.storage.metadata import ProjectError
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.triggers import TriggerStore
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.data_widgets import DataPage, DataTask, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button
from dataflow.ui.trigger_panel import TriggerPanel

__all__ = ["SchedulePage", "local_time"]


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
        self.workflow_ids = set()
        self.workflow_schedules = set()
        self.triggers = []
        self._probe_task = None
        self._closing = False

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

        self.trigger_panel = TriggerPanel(self)
        self.trigger_version = self.trigger_panel.trigger_version
        self.trigger_source = self.trigger_panel.trigger_source
        self.trigger_kind = self.trigger_panel.trigger_kind
        self.trigger_path = self.trigger_panel.trigger_path
        self.trigger_pattern = self.trigger_panel.trigger_pattern
        self.trigger_browse = self.trigger_panel.trigger_browse
        self.stable = self.trigger_panel.stable
        self.retries = self.trigger_panel.retries
        self.backoff = self.trigger_panel.backoff
        self.trigger_report = self.trigger_panel.trigger_report
        self.notify = self.trigger_panel.notify
        self.trigger_add = self.trigger_panel.trigger_add
        self.trigger_selection = self.trigger_panel.trigger_selection
        self.trigger_enable = self.trigger_panel.trigger_enable
        self.trigger_disable = self.trigger_panel.trigger_disable
        self.trigger_table = self.trigger_panel.trigger_table
        self.attempt_table = self.trigger_panel.attempt_table
        self.content.addWidget(self.trigger_panel.card)
        self.content.addStretch()

        self.version.currentIndexChanged.connect(self.update_controls)
        self.selection.currentIndexChanged.connect(self.update_controls)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self._timer_poll)
        self.timer.start()
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.workflow_ids = set()
        self.workflow_schedules = set()
        self.triggers = []
        self.refresh_sources()

    def refresh_sources(self):
        if self.busy:
            return
        previous, selected = self.version.currentData(), self.selection.currentData()
        previous_trigger, selected_trigger = (
            self.trigger_version.currentData(),
            self.trigger_selection.currentData(),
        )
        self.trigger_panel.reset_combos()
        self.triggers = []
        self.version.blockSignals(True)
        self.selection.blockSignals(True)
        self.version.clear()
        self.version.addItem("Choose a saved version", None)
        self.selection.clear()
        self.selection.addItem("Choose a schedule", None)
        self.versions = []
        self.schedules = []
        self.workflow_ids = set()
        self.workflow_schedules = set()
        try:
            if self.project:
                self.versions = PipelineStore(self.project).list_versions()
                workflow_versions = WorkflowStore(self.project).list_versions()
                self.versions.extend(workflow_versions)
                self.workflow_ids = {v.version_id for v in workflow_versions}
                store = ScheduleStore(self.project)
                workflow_store = ScheduleStore(self.project, workflow=True)
                wf_schedules = workflow_store.list()
                self.schedules = store.list() + wf_schedules
                self.workflow_schedules = {s.schedule_id for s in wf_schedules}
                names = {v.version_id: f"{v.name} v{v.version_no}" for v in self.versions}
                for version in self.versions:
                    self.version.addItem(names[version.version_id], version.version_id)
                for sched in self.schedules:
                    self.selection.addItem(
                        f"{names.get(sched.version_id, sched.version_id)} · {sched.schedule_id[:8]}",
                        sched.schedule_id,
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
                self.triggers = self.trigger_panel.populate(self.versions, names, local_time)
            else:
                self.trigger_panel.clear_tables()
                fill_table(self.table, (), ())
                fill_table(self.history, (), ())
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))
        finally:
            self.version.setCurrentIndex(max(0, self.version.findData(previous)))
            self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
            self.version.blockSignals(False)
            self.selection.blockSignals(False)
            self.trigger_panel.restore_selection(previous_trigger, selected_trigger)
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
        self.trigger_panel.update_slots()

    def _browse_trigger(self):
        self.trigger_panel.browse_trigger()

    def _add_trigger(self):
        self.trigger_panel.add_trigger()

    def _enable_trigger(self, enabled):
        self.trigger_panel.enable_trigger(enabled)

    def _timer_poll(self):
        if (
            self._closing
            or self.busy
            or self._probe_task is not None
            or self.other_busy()
            or QApplication.activeModalWidget()
        ):
            return
        now = datetime.now(UTC)
        catalog = self.catalog

        def probe():
            eligible_projects = []
            for project in catalog.list_projects():
                if not project.available or project.archived:
                    continue
                try:
                    if eligible(project, now):
                        eligible_projects.append(project)
                except (ProjectError, OSError, sqlite3.Error):
                    continue
            return eligible_projects

        def probe_ready(projects):
            if self._closing or not projects:
                return
            if self.busy or self.other_busy() or QApplication.activeModalWidget():
                return
            self._start_poll(projects, now)

        def probe_failed(message):
            if not self._closing:
                self.notice.setText(f"Scheduler could not check projects: {message}")

        def probe_finished():
            task, self._probe_task = self._probe_task, None
            if task is not None:
                task.deleteLater()

        task = self._probe_task = DataTask(probe, self)
        task.result.connect(probe_ready)
        task.failed.connect(probe_failed)
        task.finished.connect(probe_finished)
        task.start()

    def poll(self):
        if self._closing or self.busy or self.other_busy() or QApplication.activeModalWidget():
            return
        self._start_poll(None, datetime.now(UTC))

    def _start_poll(self, projects, now):
        self._did_run = False
        self._show_notification = False
        previous_notice = self.notice.text()
        catalog = self.catalog

        def work():
            target_projects = projects if projects is not None else catalog.list_projects()
            return poll_projects_deferred(target_projects, now)

        def ready(payload):
            outcomes, pending_reports = payload
            finalized_details = {}
            for project, run_id, workflow, fmt, store_kind, target_ids, _notify in pending_reports:
                try:
                    path = scheduled_report(project, run_id, workflow, fmt)
                    detail = f"Report: {path.name}"
                except Exception as exc:  # noqa: BLE001 - data publication has completed
                    detail = f"Run completed; report failed: {exc}"
                try:
                    if store_kind == "schedule":
                        ScheduleStore(project, workflow=workflow).update_report_detail(
                            target_ids[0], detail
                        )
                    elif store_kind == "trigger":
                        TriggerStore(project).update_report_detail(
                            target_ids[0], target_ids[1], detail
                        )
                except Exception as exc:  # noqa: BLE001 - report generated; metadata update best-effort
                    detail = f"{detail} ({exc})"
                if run_id is not None:
                    finalized_details[run_id] = detail

            self.notice.setText(previous_notice)
            if outcomes:
                self._did_run = True
                self._show_notification = any(len(res) < 4 or res[3] for _, res in outcomes)
                if not self._show_notification:
                    return
                messages = []
                for name, res in outcomes:
                    if len(res) >= 4 and not res[3]:
                        continue
                    status, run_id, detail = res[0], res[1], res[2]
                    if run_id is not None and run_id in finalized_details:
                        detail = finalized_details[run_id]
                    messages.append(
                        f"Scheduled run for {name}: {status}" + (f" - {detail}" if detail else "")
                    )
                if messages:
                    self.notice.setText("; ".join(messages))

        self.run_task(work, ready, "Checking automation...")
        self.changed(False, False, False)
        if self.task is not None:
            self.task.finished.connect(self._finished_schedule)

    def _finished_schedule(self):
        if self._did_run:
            self.refresh_sources()
        self.changed(True, self._show_notification, self._did_run)

    def wait_probe(self):
        self._closing = True
        self.timer.stop()
        if self._probe_task is not None and self._probe_task.isRunning():
            self._probe_task.wait(5000)

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for widget in (self.version, self.when, self.interval, self.selection, self.report_format):
            widget.setEnabled(enabled)
        self.add.setEnabled(enabled and self.version.currentData() is not None)
        selected = next(
            (s for s in self.schedules if s.schedule_id == self.selection.currentData()), None
        )
        self.enable.setEnabled(enabled and selected is not None and not selected.enabled)
        self.disable.setEnabled(enabled and selected is not None and selected.enabled)
        self.trigger_panel.update_controls(enabled, self.triggers)
