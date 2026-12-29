"""Multi-source workflow authoring, execution, node previews and history."""

import json
from dataclasses import replace
from itertools import pairwise
from threading import Event
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
)

from dataflow.engine.workflow import Node, evaluate
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, fields, label, make_button
from dataflow.ui.workflow_canvas import (
    WorkflowItem,
    render_workflow_graph,
    update_workflow_edges,
)
from dataflow.ui.workflow_dialogs import (
    collect_run_passwords,
    configure_workflow_node,
    pick_option,
)

__all__ = ["WorkflowItem", "WorkflowPage"]


class WorkflowPage(DataPage):
    node_finished = Signal(object)

    def __init__(self):
        super().__init__(PAGES["workflow"])
        self.nodes = []
        self.items = {}
        self.edges = []
        self.rendering = False
        self.loading = False
        self.dirty = False
        self.cancelled = Event()
        self.versions = []
        self.results = {}
        self.workflow_id = None
        self.saved_version = None

        self.saved = QComboBox()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Workflow name")
        self.content.addLayout(fields(("Saved version", self.saved), ("Workflow name", self.name)))
        self.new = make_button("New", "workflowNew", self._new)
        self.save = make_button("Save version", "workflowSave", self._save, primary=True)
        self.run = make_button("Run saved version", "workflowRun", self._run, primary=True)
        row = QHBoxLayout()
        self.convert = make_button("Convert pipeline", "workflowConvert", self._convert)
        for button in (self.new, self.save, self.run, self.convert):
            row.addWidget(button)
        self.cancel = make_button("Cancel", "workflowCancel", self.cancelled.set)
        row.addWidget(self.cancel)
        self.content.addLayout(row)
        self.content.addWidget(
            label(
                "Build a workflow from source nodes, then connect each branch to an output.",
                "cardText",
                True,
            )
        )
        self.kind = QComboBox()
        self.kind.addItems(("source", "rule", "join", "append", "output", "destination"))
        self.selection = QComboBox()
        self.content.addLayout(fields(("Node type", self.kind), ("Selected node", self.selection)))
        self.add = make_button("Add node", "workflowAdd", self._add)
        self.edit = make_button("Edit / connect", "workflowEdit", self._edit)
        self.remove = make_button("Remove node", "workflowRemove", self._remove)
        self.preview = make_button("Preview workflow", "workflowPreview", self._preview)
        row = QHBoxLayout()
        for button in (self.add, self.edit, self.remove, self.preview):
            row.addWidget(button)
        self.content.addLayout(row)
        self.scene = QGraphicsScene(self)
        self.graph = QGraphicsView(self.scene)
        self.graph.setObjectName("workflowGraph")
        self.graph.setMinimumHeight(260)
        self.graph.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.scene.selectionChanged.connect(self._select_graph)
        self.content.addWidget(self.graph)
        self.table = data_table("workflowNodePreview")
        self.content.addWidget(self.table)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(180)
        self.content.addWidget(self.log)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.content.addWidget(self.progress)
        self.node_finished.connect(self._progress)
        self.content.addWidget(self.notice)
        self.history = QComboBox()
        self.content.addLayout(fields(("Run history", self.history)))
        self.history_view = make_button("View run details", "workflowHistory", self._history)
        self.content.addWidget(self.history_view)
        self.content.addStretch()

        self.saved.currentIndexChanged.connect(self._load)
        self.selection.currentIndexChanged.connect(self._show_node)
        self.name.textChanged.connect(self._on_name_changed)

        tab_chain = (
            self.saved,
            self.name,
            self.new,
            self.save,
            self.run,
            self.convert,
            self.kind,
            self.selection,
            self.add,
            self.edit,
            self.remove,
            self.preview,
            self.graph,
            self.history,
            self.history_view,
        )
        for first, second in pairwise(tab_chain):
            self.setTabOrder(first, second)

        save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_shortcut.activated.connect(self._shortcut_save)
        run_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        run_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        run_shortcut.activated.connect(self._shortcut_run)

        self.set_project(None)

    def _shortcut_save(self):
        if self.save.isEnabled():
            self._save()

    def _shortcut_run(self):
        if self.run.isEnabled():
            self._run()

    def _on_name_changed(self):
        if not self.loading:
            self.dirty = True

    def _confirm_discard(self):
        if self.loading or not self.dirty or not self.nodes:
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved workflow changes",
            "Discard unsaved workflow changes?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self._reset()
        self.refresh_sources()

    def refresh_sources(self):
        if self.busy:
            return
        previous = self.saved.currentData()
        self.saved.blockSignals(True)
        self.saved.clear()
        self.saved.addItem("Choose a saved version", None)
        self.history.clear()
        self.history.addItem("Choose a run", None)
        self.versions = WorkflowStore(self.project).list_versions() if self.project else []
        for version in self.versions:
            self.saved.addItem(f"{version.name} v{version.version_no}", version.version_id)
        if self.project:
            for run in WorkflowStore(self.project).history():
                self.history.addItem(
                    f"{run['created_at']} - {run['status']} - {run['run_id'][:8]}", run
                )
        self.saved.setCurrentIndex(max(0, self.saved.findData(previous)))
        self.saved.blockSignals(False)
        self.update_controls()

    def _reset(self):
        self.loading = True
        try:
            self.nodes, self.results = [], {}
            self.workflow_id = self.saved_version = None
            self.name.clear()
            self.saved.blockSignals(True)
            self.saved.setCurrentIndex(0)
            self.saved.blockSignals(False)
            self.dirty = False
        finally:
            self.loading = False
        self._render()

    def _new(self):
        if not self._confirm_discard():
            return
        self._reset()

    def _load(self):
        if self.loading:
            return
        version = next((v for v in self.versions if v.version_id == self.saved.currentData()), None)
        if not version:
            return
        if not self._confirm_discard():
            self.saved.blockSignals(True)
            self.saved.setCurrentIndex(max(0, self.saved.findData(self.saved_version)))
            self.saved.blockSignals(False)
            return
        self.loading = True
        try:
            self.nodes = list(version.nodes)
            self.name.setText(version.name)
            self.workflow_id, self.saved_version = version.workflow_id, version.version_id
            self.results = {}
            self.dirty = False
        finally:
            self.loading = False
        self._render()

    def _change(self, old=None):
        try:
            node = configure_workflow_node(
                self, self.project, self.nodes, old.kind if old else self.kind.currentText(), old
            )
            if node:
                candidate = (
                    [node if n.node_id == node.node_id else n for n in self.nodes]
                    if old
                    else [*self.nodes, node]
                )
                from dataflow.engine.workflow import ordered_nodes

                ordered_nodes(candidate, require_outputs=False)
                self.nodes = candidate
                self.saved_version, self.results = None, {}
                self.dirty = True
                self._render(node.node_id)
        except (ValueError, RuntimeError, OSError) as exc:
            self.notice.setText(str(exc))

    def _add(self):
        self._change()

    def _edit(self):
        node = next((n for n in self.nodes if n.node_id == self.selection.currentData()), None)
        if node:
            self._change(node)

    def _remove(self):
        key = self.selection.currentData()
        if any(key in n.inputs for n in self.nodes):
            self.notice.setText("Remove or reconnect downstream nodes first.")
            return
        self.nodes = [n for n in self.nodes if n.node_id != key]
        self.saved_version, self.results = None, {}
        self.dirty = True
        self._render()

    def _select_graph(self):
        if not self.rendering:
            selected = [
                item for item in self.scene.selectedItems() if isinstance(item, WorkflowItem)
            ]
            if selected:
                self.selection.setCurrentIndex(self.selection.findData(selected[0].node_id))

    def _move(self, key, value):
        if self.rendering:
            return
        self.nodes = [
            replace(n, position=(value.x(), value.y())) if n.node_id == key else n
            for n in self.nodes
        ]
        self.dirty = True
        update_workflow_edges(self.scene, self.items, self.edges)

    def _render(self, selected=None):
        self.rendering = True
        self.selection.blockSignals(True)
        self.selection.clear()
        self.items, self.edges = render_workflow_graph(self.scene, self.nodes, self._move)
        for node in self.nodes:
            self.selection.addItem(f"{node.name} ({node.kind})", node.node_id)
        self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
        self.selection.blockSignals(False)
        self.rendering = False
        self._show_node()
        self.update_controls()

    def _convert(self):
        from dataflow.engine.pipeline import order_steps
        from dataflow.storage.lineage import _descriptor
        from dataflow.storage.pipelines import PipelineStore

        if not self._confirm_discard():
            return
        versions = PipelineStore(self.project).list_versions()
        try:
            selected = pick_option(
                self,
                "Convert a saved pipeline into a separate workflow",
                [(f"{v.name} v{v.version_no}", v.version_id) for v in versions],
            )
            if selected is None:
                return
            version = next(v for v in versions if v.version_id == selected)
            params = {
                "source_id": version.source_id,
                "follow_latest": version.source_revision is None,
            }
            if version.source_revision:
                params["revision"] = _descriptor(self.project, version.source_revision)
            nodes = [Node("source", "source", "Pipeline source", params=params)]
            for step in order_steps(version.steps):
                if step.enabled:
                    nodes.append(
                        Node(
                            uuid4().hex,
                            "rule",
                            step.operation.title(),
                            (nodes[-1].node_id,),
                            {"step": replace(step, depends_on=()).to_dict()},
                        )
                    )
            nodes.append(Node("output", "output", "Clean output", (nodes[-1].node_id,)))
            self._reset()
            self.loading = True
            try:
                self.nodes = nodes
                self.name.setText(version.name + " workflow")
                self.dirty = False
            finally:
                self.loading = False
            self._render()
            self.notice.setText(
                "Converted to a new workflow draft. Save to create its first version."
            )
        except (ValueError, RuntimeError) as exc:
            self.notice.setText(str(exc))

    def _progress(self, data):
        self.progress.setValue(self.progress.value() + 1)
        self.notice.setText(f"{data['name']}: {data['rows_out']} rows")

    def _show_node(self):
        result = self.results.get(self.selection.currentData())
        fill_table(
            self.table,
            result.dataset.columns if result else (),
            [r.values for r in result.dataset.rows[:100]] if result else [],
        )
        self.log.setPlainText(
            json.dumps(result.log, indent=2, default=str)[:25000] if result else ""
        )
        self.update_controls()

    def _save(self):
        try:
            version = WorkflowStore(self.project).save(
                self.name.text(), self.nodes, self.workflow_id
            )
            self.workflow_id, self.saved_version = version.workflow_id, version.version_id
            self.nodes = list(version.nodes)
            self.dirty = False
            self.refresh_sources()
            self.saved.setCurrentIndex(self.saved.findData(version.version_id))
            self.notice.setText(f"Saved version {version.version_no}.")
        except Exception as exc:  # noqa: BLE001 - report operation failure
            self.notice.setText(str(exc))

    def _preview(self):
        project, nodes = self.project, tuple(self.nodes)
        self.cancelled.clear()
        self.progress.setRange(0, max(1, len(self.nodes)))
        self.progress.setValue(0)

        def ready(results):
            self.results = results
            self._show_node()
            self.notice.setText("Preview complete. Select any node to inspect its first 100 rows.")

        self.run_task(
            lambda: evaluate(
                project,
                nodes,
                require_outputs=False,
                is_cancelled=self.cancelled.is_set,
                on_node=lambda _, log: self.node_finished.emit(log),
            ),
            ready,
            "Evaluating workflow…",
        )

    def _run(self):
        project, version = self.project, self.saved_version
        self.cancelled.clear()
        self.progress.setRange(0, max(1, len(self.nodes)))
        self.progress.setValue(0)
        passwords = collect_run_passwords(self, project, self.nodes)
        if passwords is None:
            return

        def ready(result):
            _, self.results, outputs = result
            self._show_node()
            self.notice.setText(
                f"Published {len(outputs)} local outputs. {sum(o.get('publication') == 'failed' for o in outputs.values())} database publications failed."
            )
            # Refresh after the worker has released the page.
            self.task.finished.connect(self.refresh_sources)

        self.run_task(
            lambda: WorkflowStore(project).run(
                version,
                passwords=passwords,
                is_cancelled=self.cancelled.is_set,
                on_node=lambda _, log: self.node_finished.emit(log),
            ),
            ready,
            "Running saved workflow…",
        )

    def _history(self):
        run = self.history.currentData()
        if run:
            self.log.setPlainText(
                json.dumps(
                    {
                        "status": run["status"],
                        "error": run["error"],
                        "outputs": run["outputs"],
                        "nodes": run["logs"],
                    },
                    indent=2,
                    default=str,
                )[:50000]
            )

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        for widget in (
            self.saved,
            self.name,
            self.new,
            self.convert,
            self.kind,
            self.add,
            self.selection,
            self.history,
            self.history_view,
        ):
            widget.setEnabled(enabled)
        for widget in (self.edit, self.remove, self.preview, self.save):
            widget.setEnabled(enabled and bool(self.nodes))
        self.run.setEnabled(enabled and self.saved_version is not None)
        if hasattr(self, "cancel"):
            self.cancel.setEnabled(self.busy)
