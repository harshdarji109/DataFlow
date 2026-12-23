"""Join two saved sources and publish a new, reusable input with an audit manifest."""

from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QVBoxLayout

from dataflow.engine.joins import join_sources, save_join
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, card, label
from dataflow.ui.projects import _button


class JoinPage(DataPage):
    def __init__(self, navigate):
        super().__init__(PAGES["joins"])
        self.sources = []
        self.result = None
        self.inputs = None
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 18, 18, 18)
        form = QFormLayout()
        self.left, self.right = QComboBox(), QComboBox()
        self.left_key, self.right_key = QComboBox(), QComboBox()
        self.mode = QComboBox()
        self.mode.addItems(["left", "inner", "right", "full"])
        for title, widget in (
            ("Left source", self.left),
            ("Left key", self.left_key),
            ("Right source", self.right),
            ("Right key", self.right_key),
            ("Join type", self.mode),
        ):
            form.addRow(title, widget)
        layout.addLayout(form)
        layout.addWidget(
            label(
                "Exact text keys; blank keys never match. Ambiguous duplicate keys are excluded and listed for review.",
                "cardText",
                True,
            )
        )
        row = QHBoxLayout()
        self.preview = _button("Compute join", "computeJoin", self._compute, primary=True)
        self.save = _button("Save joined source", "saveJoin", self._save)
        row.addWidget(self.preview)
        row.addWidget(self.save)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.notice)
        self.content.addWidget(panel)
        for title, attr in (
            ("Joined rows (first 100)", "result_table"),
            ("Join issues (first 100)", "issue_table"),
        ):
            section = card()
            sl = QVBoxLayout(section)
            sl.setContentsMargins(18, 18, 18, 18)
            sl.addWidget(label(title, "sectionHeading"))
            table = data_table(attr, 210)
            setattr(self, attr, table)
            sl.addWidget(table)
            self.content.addWidget(section)
        self.content.addStretch()
        self.left.currentIndexChanged.connect(lambda: self._keys(self.left, self.left_key))
        self.right.currentIndexChanged.connect(lambda: self._keys(self.right, self.right_key))
        for widget in (self.left_key, self.right_key, self.mode):
            widget.currentIndexChanged.connect(self._invalidate)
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
        try:
            self.sources = SourceStore(self.project).list_sources() if self.project else []
        except Exception as exc:  # noqa: BLE001 - UI boundary
            self.sources = []
            self.notice.setText(str(exc))
        for combo in (self.left, self.right):
            selected = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Select source", None)
            for source in self.sources:
                combo.addItem(source.title, source.source_id)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
            combo.blockSignals(False)
        self._keys(self.left, self.left_key)
        self._keys(self.right, self.right_key)

    def _source(self, combo):
        return next((s for s in self.sources if s.source_id == combo.currentData()), None)

    def _keys(self, combo, keys):
        previous = keys.currentText()
        keys.blockSignals(True)
        keys.clear()
        source = self._source(combo)
        if source:
            keys.addItems(source.columns)
            if previous in source.columns:
                keys.setCurrentText(previous)
        keys.blockSignals(False)
        self._invalidate()

    def _invalidate(self, *_):
        self.result = self.inputs = None
        fill_table(self.result_table, (), ())
        fill_table(self.issue_table, (), ())
        self.notice.setText("Choose two saved sources and their corresponding keys.")
        self.update_controls()

    def _compute(self):
        self._invalidate()
        self.inputs = (
            self._source(self.left),
            self._source(self.right),
            [self.left_key.currentText()],
            [self.right_key.currentText()],
            self.mode.currentText(),
        )
        inputs = self.inputs

        def ready(result):
            self.result = result
            fill_table(
                self.result_table,
                result.dataset.columns,
                [r.values for r in result.dataset.rows[:100]],
            )
            fill_table(
                self.issue_table,
                ("Side", "Row", "Key", "Reason"),
                [(i.side, i.row, str(i.key), i.reason) for i in result.issues[:100]],
            )
            self.notice.setText(
                f"Matched {result.matched} keys; {len(result.dataset.rows)} output rows; {len(result.issues)} review issues."
            )

        self.run_task(lambda: join_sources(*inputs), ready, "Joining both complete sources.")

    def _save(self):
        project, result, inputs = self.project, self.result, self.inputs
        if result is None:
            return

        def ready(value):
            self.result = None
            self.notice.setText(
                f"Saved {value[0].title}. Select it in Data profile or Pipelines. Audit: {value[1].name}"
            )

        self.run_task(
            lambda: save_join(project, result, *inputs), ready, "Saving joined source and audit."
        )

    def update_controls(self):
        enabled = bool(self.project and not self.busy)
        for w in (self.left, self.right, self.left_key, self.right_key, self.mode):
            w.setEnabled(enabled)
        self.preview.setEnabled(
            enabled
            and bool(
                self.left.currentData()
                and self.right.currentData()
                and self.left.currentData() != self.right.currentData()
                and self.left_key.currentText()
                and self.right_key.currentText()
            )
        )
        self.save.setEnabled(enabled and self.result is not None)
