"""Multi-source workflow authoring, execution, node previews and history."""

import json
from dataclasses import replace
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QPointF, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
)

from dataflow.engine.pipeline import Step
from dataflow.engine.workflow import Node, evaluate
from dataflow.storage.sources import SourceStore
from dataflow.storage.workflows import WorkflowStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, fields, label, make_button
from dataflow.ui.step_dialog import StepDialog


class WorkflowItem(QGraphicsRectItem):
    def __init__(self, node, moved):
        super().__init__(0, 0, 175, 56)
        self.node_id = node.node_id
        self.moved = moved
        self.setBrush(QColor("#e8f0f5"))
        self.setPen(QPen(QColor("#728b9d")))
        self.setZValue(1)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        title = QGraphicsSimpleTextItem(f"{node.kind.title()} - {node.name[:20]}", self)
        title.setPos(6, 17)
        self.setToolTip(node.name)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.moved(self.node_id, value)
        return super().itemChange(change, value)


class WorkflowPage(DataPage):
    node_finished = Signal(object)

    def __init__(self):
        super().__init__(PAGES["workflow"])
        self.nodes = []
        self.items = {}
        self.edges = []
        self.rendering = False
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
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.project = project
        self.generation += 1
        self._new()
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

    def _new(self):
        self.nodes, self.results = [], {}
        self.workflow_id = self.saved_version = None
        self.name.clear()
        self.saved.blockSignals(True)
        self.saved.setCurrentIndex(0)
        self.saved.blockSignals(False)
        self._render()

    def _load(self):
        version = next((v for v in self.versions if v.version_id == self.saved.currentData()), None)
        if version:
            self.nodes = list(version.nodes)
            self.name.setText(version.name)
            self.workflow_id, self.saved_version = version.workflow_id, version.version_id
            self.results = {}
            self._render()

    def _pick(self, title, options, current=None):
        if not options:
            raise ValueError("Add the required upstream nodes or registered sources first.")
        names = [name for name, _ in options]
        index = next((i for i, (_, value) in enumerate(options) if value == current), 0)
        chosen, ok = QInputDialog.getItem(self, "Workflow node", title, names, index, False)
        return options[names.index(chosen)][1] if ok else None

    def _configure(self, kind, old=None):
        name, ok = QInputDialog.getText(
            self, "Workflow node", "Node name", text=old.name if old else kind.title()
        )
        if not ok:
            return
        node_id = old.node_id if old else uuid4().hex
        params = dict(old.params) if old else {}
        inputs = []
        if kind == "source":
            sources = SourceStore(self.project).list_sources()
            source_id = self._pick(
                "Registered source",
                [(f"{s.title} - {s.source_id[:8]}", s.source_id) for s in sources],
                params.get("source_id"),
            )
            if source_id is None:
                return
            follow = self._pick(
                "Source revision",
                [("Pin current revision", False), ("Follow latest saved source", True)],
                params.get("follow_latest", False),
            )
            if follow is None:
                return
            params = {"source_id": source_id, "follow_latest": follow}
        else:
            options = [
                (f"{n.name} - {n.node_id[:6]}", n.node_id)
                for n in self.nodes
                if n.node_id != node_id and n.kind not in ("output", "destination")
            ]
            count = 2 if kind in ("join", "append") else 1
            if kind == "append":
                count, ok = QInputDialog.getInt(
                    self,
                    "Append",
                    "Number of inputs",
                    max(2, len(old.inputs) if old else 2),
                    2,
                    100,
                )
                if not ok:
                    return
            for index in range(count):
                prior = old.inputs[index] if old and index < len(old.inputs) else None
                input_id = self._pick(
                    f"Input {index + 1}",
                    [(n, key) for n, key in options if key not in inputs],
                    prior,
                )
                if input_id is None:
                    return
                inputs.append(input_id)
            if kind in ("rule", "join"):
                # Preflight only the selected ancestors, allowing other branches to be incomplete.
                by_id = {n.node_id: n for n in self.nodes}
                ancestors = set()

                def visit(key):
                    if key in ancestors:
                        return
                    ancestors.add(key)
                    for parent in by_id[key].inputs:
                        visit(parent)

                for key in inputs:
                    visit(key)
                schemas = evaluate(
                    self.project,
                    [n for n in self.nodes if n.node_id in ancestors],
                    schema_only=True,
                    require_outputs=False,
                )
                if kind == "rule":
                    dialog = StepDialog(
                        schemas[inputs[0]].dataset.columns,
                        Step.from_dict(params["step"]) if "step" in params else None,
                        self,
                    )
                    if not dialog.exec():
                        return
                    params = {"step": dialog.result_step.to_dict()}
                else:
                    left, right = [schemas[key].dataset.columns for key in inputs]
                    left_key = self._pick(
                        "Left join key",
                        [(c, c) for c in left],
                        (params.get("left_keys") or [None])[0],
                    )
                    if left_key is None:
                        return
                    right_key = self._pick(
                        "Right join key",
                        [(c, c) for c in right],
                        (params.get("right_keys") or [None])[0],
                    )
                    if right_key is None:
                        return
                    mode = self._pick(
                        "Join mode",
                        [(c, c) for c in ("left", "inner", "right", "full")],
                        params.get("mode"),
                    )
                    if mode is None:
                        return
                    params = {"left_keys": [left_key], "right_keys": [right_key], "mode": mode}
        if kind == "destination":
            from dataflow.storage.connections import ConnectionStore

            profile_id = self._pick(
                "Saved destination connection",
                [
                    (p.name + " - " + p.connection_id[:6], p.connection_id)
                    for p in ConnectionStore(self.project).list()
                ],
                params.get("connection_id"),
            )
            if profile_id is None:
                return
            profile = next(
                p for p in ConnectionStore(self.project).list() if p.connection_id == profile_id
            )
            schema, ok = QInputDialog.getText(
                self,
                "Destination",
                "Schema",
                text=params.get("schema", "public" if profile.kind == "PostgreSQL" else "main"),
            )
            if not ok:
                return
            table, ok = QInputDialog.getText(
                self, "Destination", "Table", text=params.get("table", "")
            )
            if not ok:
                return
            append = self._pick(
                "Publication mode",
                [("New table", False), ("Append to existing table", True)],
                params.get("append", False),
            )
            if append is None:
                return
            params = {
                "connection_id": profile_id,
                "schema": schema,
                "table": table,
                "append": append,
            }
        return Node(
            node_id, kind, name.strip(), tuple(inputs), params, old.position if old else None
        )

    def _change(self, old=None):
        try:
            node = self._configure(old.kind if old else self.kind.currentText(), old)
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
        self._update_edges()

    def _update_edges(self):
        for line, parent, child in self.edges:
            start = self.items[parent].pos() + QPointF(175, 28)
            end = self.items[child].pos() + QPointF(0, 28)
            line.setLine(start.x(), start.y(), end.x(), end.y())
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))

    def _render(self, selected=None):
        from dataflow.engine.workflow import ordered_nodes

        self.rendering = True
        self.selection.blockSignals(True)
        self.selection.clear()
        self.scene.clear()
        self.items, self.edges = {}, []
        if self.nodes:
            levels, counts = {}, {}
            for node in ordered_nodes(self.nodes, require_outputs=False):
                level = 1 + max((levels[p] for p in node.inputs), default=-1)
                levels[node.node_id] = level
                lane = counts.get(level, 0)
                counts[level] = lane + 1
                item = WorkflowItem(node, self._move)
                self.scene.addItem(item)
                self.items[node.node_id] = item
                item.setPos(*(node.position or (level * 205, lane * 80)))
                for parent in node.inputs:
                    line = self.scene.addLine(0, 0, 0, 0, QPen(QColor("#71869b"), 2))
                    self.edges.append((line, parent, node.node_id))
            for node in self.nodes:
                self.selection.addItem(f"{node.name} ({node.kind})", node.node_id)
        self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
        self.selection.blockSignals(False)
        self._update_edges()
        self.rendering = False
        self._show_node()
        self.update_controls()

    def _convert(self):
        from dataflow.engine.pipeline import order_steps
        from dataflow.storage.lineage import _descriptor
        from dataflow.storage.pipelines import PipelineStore

        versions = PipelineStore(self.project).list_versions()
        try:
            selected = self._pick(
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
            self._new()
            self.nodes = nodes
            self.name.setText(version.name + " workflow")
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
        from dataflow.storage.connections import ConnectionStore

        profiles = {p.connection_id: p for p in ConnectionStore(project).list()}
        passwords = {}
        destinations = [n for n in self.nodes if n.kind == "destination"]
        if (
            destinations
            and QMessageBox.question(
                self,
                "Publish workflow destinations",
                "Run the configured database publications after saving local outputs?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        for node in destinations:
            profile = profiles.get(node.params["connection_id"])
            if profile and profile.kind == "PostgreSQL" and profile.connection_id not in passwords:
                password, ok = QInputDialog.getText(
                    self,
                    "Database credentials",
                    f"Password for {profile.name}",
                    QLineEdit.EchoMode.Password,
                )
                if not ok:
                    return
                passwords[profile.connection_id] = password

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
