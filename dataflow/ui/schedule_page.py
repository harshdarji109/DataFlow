"""App-lifetime scheduler with project-safe, immutable-version targets."""

from datetime import UTC, datetime

from PySide6.QtCore import QDateTime, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateTimeEdit,
    QFormLayout,
    QHBoxLayout,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.scheduler import execute_due
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore, utc_text
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, label
from dataflow.ui.projects import _button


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
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(label("Schedule a saved pipeline version", "sectionHeading"))
        form = QFormLayout()
        self.version = QComboBox()
        self.when = QDateTimeEdit(QDateTime.currentDateTime().addSecs(60))
        self.when.setCalendarPopup(True)
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.interval = QSpinBox()
        self.interval.setRange(0, 525600)
        self.interval.setSpecialValueText("Once")
        self.interval.setSuffix(" min")
        form.addRow("Pipeline version", self.version)
        form.addRow("Start (local time)", self.when)
        form.addRow("Repeat interval", self.interval)
        layout.addLayout(form)
        layout.addWidget(
            label(
                "DataFlow must be open. A missed repeating interval is coalesced into one run on reopen. Scheduled runs wait for other data operations.",
                "cardText",
                True,
            )
        )
        self.add = _button("Save schedule", "saveSchedule", self._add, primary=True)
        layout.addWidget(self.add)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(label("Saved schedules", "sectionHeading"))
        self.selection = QComboBox()
        layout.addWidget(self.selection)
        row = QHBoxLayout()
        self.enable = _button("Enable", "enableSchedule", lambda: self._enable(True))
        self.disable = _button("Disable", "disableSchedule", lambda: self._enable(False))
        row.addWidget(self.enable)
        row.addWidget(self.disable)
        row.addStretch()
        layout.addLayout(row)
        self.table = data_table("scheduleTable", 200)
        layout.addWidget(self.table)
        self.content.addWidget(panel)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(label("Scheduled execution history", "sectionHeading"))
        self.history = data_table("scheduleHistory", 210)
        layout.addWidget(self.history)
        self.content.addWidget(panel)
        self.content.addStretch()
        self.version.currentIndexChanged.connect(self.update_controls)
        self.selection.currentIndexChanged.connect(self.update_controls)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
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
                store = ScheduleStore(self.project)
                self.schedules = store.list()
                names = {v.version_id: f"{v.name} v{v.version_no}" for v in self.versions}
                for version in self.versions:
                    self.version.addItem(names[version.version_id], version.version_id)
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
                        for start, status, run, detail, sid, due in store.history()
                    ],
                )
            else:
                fill_table(self.table, (), ())
                fill_table(self.history, (), ())
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))
        finally:
            self.version.setCurrentIndex(max(0, self.version.findData(previous)))
            self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
            self.version.blockSignals(False)
            self.selection.blockSignals(False)
        self.update_controls()

    def _add(self):
        try:
            start = datetime.fromtimestamp(self.when.dateTime().toSecsSinceEpoch(), UTC)
            ScheduleStore(self.project).save(
                self.version.currentData(), start, self.interval.value()
            )
            self.refresh_sources()
            self.notice.setText("Schedule saved. Keep DataFlow open for automatic execution.")
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def _enable(self, enabled):
        try:
            ScheduleStore(self.project).set_enabled(self.selection.currentData(), enabled)
            self.refresh_sources()
            self.notice.setText("Schedule updated.")
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.notice.setText(str(exc))

    def poll(self):
        if self.busy or self.other_busy() or QApplication.activeModalWidget():
            return
        try:
            now = datetime.now(UTC)
            project = next(
                (
                    p
                    for p in self.catalog.list_projects()
                    if p.available
                    and not p.archived
                    and any(
                        s.enabled and s.next_at <= utc_text(now) for s in ScheduleStore(p).list()
                    )
                ),
                None,
            )
        except Exception as exc:  # noqa: BLE001 - scheduler polling boundary
            self.notice.setText(f"Scheduler could not check projects: {exc}")
            return
        if not project:
            return

        def ready(result):
            if result:
                self.notice.setText(
                    f"Scheduled run for {project.name}: {result[0]}"
                    + (f" — {result[2]}" if result[2] else "")
                )

        self.run_task(
            lambda: execute_due(project, now),
            ready,
            f"Running scheduled pipeline for {project.name}.",
        )
        self.changed(False)
        self.task.finished.connect(self._finished_schedule)

    def _finished_schedule(self):
        self.refresh_sources()
        self.changed(True)

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for w in (self.version, self.when, self.interval, self.selection):
            w.setEnabled(enabled)
        self.add.setEnabled(enabled and self.version.currentData() is not None)
        selected = next(
            (s for s in self.schedules if s.schedule_id == self.selection.currentData()), None
        )
        self.enable.setEnabled(enabled and selected is not None and not selected.enabled)
        self.disable.setEnabled(enabled and selected is not None and selected.enabled)
