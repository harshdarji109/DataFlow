"""Capture, compare and restore dataset versions."""

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from dataflow.engine.dataset_diff import as_query_result, choices, compare
from dataflow.reports.exporters import export_query
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, fields, label, make_button


class DataTimePage(DataPage):
    def __init__(self):
        super().__init__(PAGES["datatime"])
        self.versions = []
        self.comparison = None
        self.page = 0
        self.loading = False
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(label("Managed source history", "sectionHeading"))
        self.source = QComboBox()
        self.source.setObjectName("timeSource")
        layout.addLayout(fields(("Registered source", self.source)))
        row = QHBoxLayout()
        self.capture = make_button(
            "Capture revision", "captureRevision", self._capture, primary=True
        )
        self.history = make_button(
            "Enable automatic history", "toggleRevisionHistory", self._toggle
        )
        row.addWidget(self.capture)
        row.addWidget(self.history)
        row.addStretch()
        layout.addLayout(row)
        self.storage = label("", "cardText", True)
        layout.addWidget(self.storage)
        retention = QHBoxLayout()
        self.keep = QSpinBox()
        self.keep.setRange(1, 1000)
        self.keep.setValue(5)
        self.prune = make_button("Review older revisions", "pruneRevisions", self._prune)
        retention.addWidget(label("Keep newest revisions", "cardText"))
        retention.addWidget(self.keep)
        retention.addWidget(self.prune)
        retention.addStretch()
        layout.addLayout(retention)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(label("Compare datasets", "sectionHeading"))
        self.old = QComboBox()
        self.old.setObjectName("timeBefore")
        self.new = QComboBox()
        self.new.setObjectName("timeAfter")
        layout.addLayout(fields(("Before", self.old), ("After", self.new)))
        self.key = QComboBox()
        self.key.setObjectName("timeKey")
        self.key.setMinimumHeight(36)
        layout.addLayout(fields(("Comparison key", self.key)))
        row = QHBoxLayout()
        self.compare_button = make_button(
            "Compare versions", "compareVersions", self._compare, primary=True
        )
        self.restore = make_button("Restore before as new source", "restoreRevision", self._restore)
        self.export = make_button("Export differences…", "exportDifferences", self._export)
        for button in (self.compare_button, self.restore, self.export):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.summary = label(
            "Capture revisions or select completed runs to compare.", "cardText", True
        )
        layout.addWidget(self.summary)
        self.content.addWidget(panel)
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label("Record differences", "sectionHeading"))
        self.table = data_table("timeDifferences", 230)
        layout.addWidget(self.table)
        row = QHBoxLayout()
        self.previous = make_button("Previous", "timePrevious", lambda: self._show(-1))
        self.next = make_button("Next", "timeNext", lambda: self._show(1))
        self.page_label = label("", "cardText")
        row.addWidget(self.previous)
        row.addWidget(self.page_label)
        row.addWidget(self.next)
        row.addStretch()
        layout.addLayout(row)
        self.details = data_table("timeFieldDetails", 145)
        layout.addWidget(label("Selected record: before and after", "sectionHeading"))
        layout.addWidget(self.details)
        self.content.addWidget(panel)
        self.content.addStretch()
        self.source.currentIndexChanged.connect(self._source_changed)
        self.old.currentIndexChanged.connect(self._version_changed)
        self.new.currentIndexChanged.connect(self._version_changed)
        self.key.currentIndexChanged.connect(self._clear)
        self.table.itemSelectionChanged.connect(self._details)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self.refresh_sources()

    def refresh_sources(self):
        old_source = self.source.currentData()
        old_before, old_after = self.old.currentData(), self.new.currentData()
        self.loading = True
        self.source.clear()
        self.source.addItem("Select a source", None)
        self.old.clear()
        self.new.clear()
        self.versions = []
        try:
            if self.project:
                for source in SourceStore(self.project).list_sources():
                    self.source.addItem(source.title, source.source_id)
                self.source.setCurrentIndex(
                    max(0, self.source.findData(old_source))
                    or (1 if self.source.count() > 1 else 0)
                )
                self.versions = choices(self.project)
                for choice in self.versions:
                    for combo in (self.old, self.new):
                        combo.addItem(f"{choice.kind.title()}: {choice.title}", choice.identifier)
                self.old.setCurrentIndex(
                    max(0, self.old.findData(old_before))
                    if old_before
                    else min(1, len(self.versions) - 1)
                )
                self.new.setCurrentIndex(
                    max(0, self.new.findData(old_after)) if self.versions else -1
                )
        except Exception as exc:  # noqa: BLE001 - project data boundary
            self.notice.setText(str(exc))
        self.loading = False
        self._source_changed()
        self._version_changed()

    def _choice(self, combo):
        return next((c for c in self.versions if c.identifier == combo.currentData()), None)

    def _source_changed(self):
        if self.loading:
            return
        source_id = self.source.currentData()
        try:
            if self.project:
                store = RevisionStore(self.project)
                self.storage.setText(
                    f"Captured revision storage: {store.storage_bytes():,} bytes · {len(store.list(source_id)) if source_id else 0} revisions for selection"
                )
                self.history.setText(
                    "Disable automatic history"
                    if source_id and store.enabled(source_id)
                    else "Enable automatic history"
                )
        except Exception as exc:  # noqa: BLE001
            self.notice.setText(str(exc))
        self.update_controls()

    def _capture(self):
        store, source_id = RevisionStore(self.project), self.source.currentData()
        self.run_task(
            lambda: store.capture(source_id), self._captured, "Capturing verified revision…"
        )

    def _captured(self, revision):
        self.notice.setText(f"Captured revision {revision.revision_id[:12]}.")
        self.refresh_sources()
        self.old.setCurrentIndex(self.old.findData(revision.revision_id))

    def _toggle(self):
        store, source_id = RevisionStore(self.project), self.source.currentData()
        if store.enabled(source_id):
            self.run_task(
                lambda: store.disable(source_id),
                lambda _: self._source_changed(),
                "Updating history setting…",
            )
        else:
            self.run_task(
                lambda: store.capture(source_id, enable=True),
                self._captured,
                "Enabling history and capturing current revision…",
            )

    def _prune(self):
        store, source_id, keep = (
            RevisionStore(self.project),
            self.source.currentData(),
            self.keep.value(),
        )
        try:
            candidates = store.prune_candidates(source_id, keep)
        except Exception as exc:  # noqa: BLE001
            self.notice.setText(str(exc))
            return
        if not candidates:
            self.notice.setText("No older unreferenced revisions are eligible for removal.")
            return
        if (
            QMessageBox.question(
                self,
                "Remove older revisions?",
                f"Remove {len(candidates)} older unreferenced revisions? This cannot be undone.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.run_task(
            lambda: store.prune(source_id, keep, [r.revision_id for r in candidates]),
            lambda result: (
                self.refresh_sources(),
                self.notice.setText(f"Removed {result[0]} revisions; freed {result[1]:,} bytes."),
            ),
            "Applying retention…",
        )

    def _version_changed(self, *_):
        if self.loading:
            return
        old, new = self._choice(self.old), self._choice(self.new)
        self.loading = True
        self.key.clear()
        self.key.addItem("Exact whole rows", None)
        if old and new:
            for column in old.columns:
                if column in new.columns:
                    self.key.addItem(column, column)
        self.loading = False
        self._clear()

    def _clear(self, *_):
        if self.loading:
            return
        self.comparison = None
        self.page = 0
        fill_table(self.table, (), ())
        fill_table(self.details, (), ())
        self.summary.setText("Choose two versions and compare.")
        self.page_label.clear()
        self.update_controls()

    def _compare(self):
        old, new, key = self._choice(self.old), self._choice(self.new), self.key.currentData()
        if old and new:
            self.run_task(
                lambda: compare(self.project, old, new, key), self._ready, "Comparing datasets…"
            )

    def _ready(self, comparison):
        self.comparison = comparison
        self.page = 0
        c = comparison
        counts = " · ".join(
            f"{status}: {c.counts.get(status, 0)}"
            for status in ("Added", "Removed", "Modified", "Unchanged", "Ambiguous")
        )

        def score(name):
            value = c.quality[name]["score"]
            return f"{value:.1f}%" if value is not None else "N/A"

        self.summary.setText(
            f"Rows {c.before_count} → {c.after_count} · {counts}\nColumns added: {', '.join(c.added_columns) or '—'} · removed: {', '.join(c.removed_columns) or '—'} · reordered: {'yes' if c.reordered else 'no'}\nQuality {score('before')} → {score('after')}"
        )
        self.notice.setText("Comparison complete. Ambiguous keys are reported separately.")
        self._show()

    def _show(self, change=0):
        if self.comparison:
            rows = self.comparison.differences
            self.page = min(max(0, self.page + change), max(0, (len(rows) - 1) // 100))
            at = self.page * 100
            fill_table(
                self.table,
                ("Status", "Key", "Changed columns", "Details"),
                [(r.status, r.key, ", ".join(r.changed), r.detail) for r in rows[at : at + 100]],
            )
            self.page_label.setText(
                f"{at + 1 if rows else 0}–{min(at + 100, len(rows))} of {len(rows)} differences"
            )
            if rows:
                self.table.selectRow(0)
        self.update_controls()

    def _details(self):
        index = self.page * 100 + self.table.currentRow()
        if (
            not self.comparison
            or self.table.currentRow() < 0
            or index >= len(self.comparison.differences)
        ):
            fill_table(self.details, (), ())
            return
        row = self.comparison.differences[index]
        before, after = row.before or {}, row.after or {}
        fill_table(
            self.details,
            ("Column", "Before", "After"),
            [
                (key, before.get(key, "(absent)"), after.get(key, "(absent)"))
                for key in dict.fromkeys((*before, *after))
            ],
        )

    def _restore(self):
        choice = self._choice(self.old)
        if choice:
            store = RevisionStore(self.project)
            self.run_task(
                lambda: (
                    store.restore(choice.identifier)
                    if choice.kind == "revision"
                    else store.restore_run(choice.identifier)
                ),
                lambda source: (
                    self.refresh_sources(),
                    self.notice.setText(f"Restored new source: {source.title}"),
                ),
                "Restoring revision…",
            )

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export comparison",
            "dataset-comparison.csv",
            "CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)",
        )
        if path and self.comparison:
            if not Path(path).suffix:
                path += ".csv"
            result = as_query_result(self.comparison)
            self.run_task(
                lambda: export_query(self.project, result, path, overwrite=Path(path).exists()),
                lambda saved: self.notice.setText(f"Comparison exported: {saved}"),
                "Exporting differences…",
            )

    def update_controls(self, *_):
        if self.loading:
            return
        enabled = bool(self.project and not self.busy)
        for widget in (self.source, self.old, self.new, self.key, self.keep):
            widget.setEnabled(enabled)
        for button in (self.capture, self.history, self.prune):
            button.setEnabled(enabled and self.source.currentData() is not None)
        old, new = self._choice(self.old), self._choice(self.new)
        self.compare_button.setEnabled(enabled and old is not None and new is not None)
        self.restore.setEnabled(enabled and old is not None)
        self.export.setEnabled(enabled and self.comparison is not None)
        self.previous.setEnabled(enabled and self.comparison is not None and self.page > 0)
        self.next.setEnabled(
            enabled
            and self.comparison is not None
            and (self.page + 1) * 100 < len(self.comparison.differences)
        )
