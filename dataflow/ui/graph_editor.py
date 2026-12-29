"""Interactive dependency canvas. Connections determine order, not separate data branches."""

from dataclasses import replace

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHBoxLayout,
    QVBoxLayout,
)

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import order_steps, validate_pipeline
from dataflow.ui.pages import label, make_button
from dataflow.ui.step_dialog import StepDialog


class Node(QGraphicsRectItem):
    def __init__(self, step, update):
        super().__init__(0, 0, 176, 76)
        self.step_id = step.step_id
        self.update_edges = update
        self.enabled = step.enabled
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setZValue(2)
        for text, y, color in (
            (step.operation.title(), 12, "#203437"),
            (step.step_id, 36, "#4d6465"),
        ):
            child = QGraphicsSimpleTextItem(text, self)
            child.setBrush(QBrush(QColor(color)))
            child.setText(QFontMetrics(child.font()).elidedText(text, Qt.TextElideMode.ElideRight, 150))
            child.setPos(12, y)
        self.setToolTip(
            f"{step.step_id}\n{step.operation}\nDrag node to move; drag right port to another node to connect."
        )

    def paint(self, painter, option, widget=None):
        painter.setBrush(QColor("#ffffff" if self.enabled else "#e4ebe8"))
        painter.setPen(QPen(QColor("#006c5e" if self.isSelected() else "#a7c2bb"), 2))
        painter.drawRoundedRect(self.rect(), 8, 8)
        painter.setBrush(QColor("#087563"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(0, 38), 6, 6)
        painter.drawEllipse(QPointF(176, 38), 6, 6)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.update_edges()
        return super().itemChange(change, value)


class Canvas(QGraphicsView):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setObjectName("pipelineCanvas")
        self.origin = None
        self.drag_edge = None
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMinimumHeight(360)
        self.setBackgroundBrush(QBrush(QColor("#eaf1ee")))

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        if painter.worldTransform().m11() < 0.35:
            return
        painter.setPen(QPen(QColor("#c7dad4"), 2))
        spacing = 24
        x0 = int(rect.left() // spacing) * spacing
        y0 = int(rect.top() // spacing) * spacing
        painter.drawPoints([
            QPointF(x, y)
            for x in range(x0, int(rect.right()) + 1, spacing)
            for y in range(y0, int(rect.bottom()) + 1, spacing)
        ])

    def fit_graph(self):
        bounds = self.scene().itemsBoundingRect().adjusted(-35, -35, 35, 35)
        self.resetTransform()
        if bounds.width() > self.viewport().width() or bounds.height() > self.viewport().height():
            self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)
        self.centerOn(bounds.center())

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.fit_graph)

    def _node(self, pos):
        for item in self.scene().items(pos):
            while item and not isinstance(item, Node):
                item = item.parentItem()
            if item:
                return item
        return next(
            (
                n
                for n in self.editor.nodes.values()
                if (n.scenePos() + QPointF(176, 38) - pos).manhattanLength() < 12
            ),
            None,
        )

    def mousePressEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        node = self._node(pos)
        if (
            node
            and event.button() == Qt.MouseButton.LeftButton
            and node.mapFromScene(pos).x() >= 163
        ):
            self.origin = node.step_id
            self.drag_edge = QGraphicsPathItem()
            self.drag_edge.setPen(QPen(QColor("#00786f"), 2, Qt.PenStyle.DashLine))
            self.scene().addItem(self.drag_edge)
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.origin and self.drag_edge:
            start = self.editor.nodes[self.origin].scenePos() + QPointF(176, 38)
            path = QPainterPath(start)
            path.lineTo(self.mapToScene(event.position().toPoint()))
            self.drag_edge.setPath(path)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.origin:
            node = self._node(self.mapToScene(event.position().toPoint()))
            origin, self.origin = self.origin, None
            if self.drag_edge:
                self.scene().removeItem(self.drag_edge)
                self.drag_edge = None
            self.viewport().unsetCursor()
            if node:
                self.editor.connect_nodes(origin, node.step_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class GraphEditor(QDialog):
    def __init__(self, columns, steps, positions=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Visual pipeline builder")
        self.resize(1040, 700)
        self.columns = tuple(columns)
        self.steps = list(steps)
        self.positions = dict(positions or {})
        self.nodes = {}
        self.edges = []
        self.rendering = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Pipeline dependencies", "pageHeading"))
        layout.addWidget(
            label(
                "Drag from a node’s right port to connect it. Unconnected steps run in list order.",
                "cardText",
                True,
            )
        )
        self.canvas = Canvas(self)
        row = QHBoxLayout()
        self.start, self.end = QComboBox(), QComboBox()
        row.addWidget(label("From", "cardText"))
        row.addWidget(self.start, 1)
        row.addWidget(label("To", "cardText"))
        row.addWidget(self.end, 1)
        row.addWidget(
            make_button(
                "Connect",
                "graphConnect",
                lambda: self.connect_nodes(self.start.currentData(), self.end.currentData()),
            )
        )
        row.addWidget(make_button("Disconnect", "graphDisconnect", self._disconnect))
        layout.addLayout(row)
        row = QHBoxLayout()
        for title, name, callback in (
            ("Add node", "graphAdd", self._add),
            ("Edit selected", "graphEdit", self._edit),
            ("Remove selected", "graphRemove", self._remove),
            ("Auto arrange", "graphArrange", self._arrange),
            ("Fit graph", "graphFit", self.canvas.fit_graph),
        ):
            row.addWidget(make_button(title, name, callback))
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.canvas, 1)
        self.notice = label("", "cardText", True)
        layout.addWidget(self.notice)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Apply graph")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._render()

    def current_positions(self):
        return {key: [node.x(), node.y()] for key, node in self.nodes.items()}

    def _render(self):
        self.rendering = True
        self.canvas.scene().clear()
        self.nodes, self.edges = {}, []
        for i, step in enumerate(self.steps):
            node = Node(step, self._edges)
            self.canvas.scene().addItem(node)
            node.setPos(
                *self.positions.get(step.step_id, [30 + (i % 4) * 218, 30 + (i // 4) * 120])
            )
            self.nodes[step.step_id] = node
        self.rendering = False
        for box in (self.start, self.end):
            box.clear()
            for step in self.steps:
                box.addItem(f"{step.operation}: {step.step_id[:16]}", step.step_id)
        if self.end.count() > 1:
            self.end.setCurrentIndex(1)
        self._edges()
        self._validate()

    def _edges(self):
        if self.rendering:
            return
        scene = self.canvas.scene()
        for edge in self.edges:
            scene.removeItem(edge)
        self.edges = []
        for step in self.steps:
            if step.step_id not in self.nodes:
                continue
            for dependency in step.depends_on:
                if dependency not in self.nodes:
                    continue
                a = self.nodes[dependency].scenePos() + QPointF(176, 38)
                b = self.nodes[step.step_id].scenePos() + QPointF(0, 38)
                path = QPainterPath(a)
                bend = max(40, abs(b.x() - a.x()) / 2)
                if b.x() <= a.x() and abs(b.y() - a.y()) >= 100:
                    # Route wrapped rows through the gap instead of crossing node labels.
                    middle = (a.y() + b.y()) / 2
                    path.lineTo(a + QPointF(24, 0))
                    path.lineTo(QPointF(a.x() + 24, middle))
                    path.lineTo(QPointF(b.x() - 24, middle))
                    path.lineTo(b - QPointF(24, 0))
                    path.lineTo(b)
                else:
                    path.cubicTo(a + QPointF(bend, 0), b - QPointF(bend, 0), b)
                path.moveTo(b - QPointF(11, 5))
                path.lineTo(b)
                path.lineTo(b - QPointF(11, -5))
                edge = QGraphicsPathItem(path)
                edge.setPen(QPen(QColor("#00786f"), 2))
                scene.addItem(edge)
                self.edges.append(edge)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))

    def _validate(self):
        try:
            ordered, _ = validate_pipeline(Dataset.from_rows(self.columns, []), self.steps)
            self.notice.setText("Valid execution order: " + " → ".join(s.step_id for s in ordered))
            return ordered
        except ValueError as exc:
            self.notice.setText(str(exc))
            return None

    def connect_nodes(self, start, end):
        if start not in self.nodes or end not in self.nodes:
            return False
        candidate = [
            replace(s, depends_on=(*s.depends_on, start))
            if s.step_id == end and start not in s.depends_on
            else s
            for s in self.steps
        ]
        try:
            order_steps(candidate)
        except ValueError as exc:
            self.notice.setText(str(exc))
            return False
        self.steps = candidate
        self._edges()
        self._validate()
        return True

    def _disconnect(self):
        start, end = self.start.currentData(), self.end.currentData()
        self.steps = [
            replace(s, depends_on=tuple(d for d in s.depends_on if d != start))
            if s.step_id == end
            else s
            for s in self.steps
        ]
        self._edges()
        self._validate()

    def _selected(self):
        return next((n.step_id for n in self.nodes.values() if n.isSelected()), None)

    def _add(self):
        try:
            _, cols = validate_pipeline(Dataset.from_rows(self.columns, []), self.steps)
        except ValueError:
            cols = self.columns
        dialog = StepDialog(cols, parent=self)
        try:
            if dialog.exec() and dialog.result_step:
                self.positions = self.current_positions()
                self.steps.append(dialog.result_step)
                self._render()
        finally:
            dialog.deleteLater()

    def _edit(self):
        key = self._selected()
        if not key:
            return
        ordered = order_steps(self.steps)
        index = next(i for i, s in enumerate(ordered) if s.step_id == key)
        step = ordered[index]
        try:
            _, cols = validate_pipeline(Dataset.from_rows(self.columns, []), ordered[:index])
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        dialog = StepDialog(cols, step, self)
        try:
            if dialog.exec() and dialog.result_step:
                self.positions = self.current_positions()
                self.steps = [
                    replace(dialog.result_step, depends_on=s.depends_on)
                    if s.step_id == key
                    else s
                    for s in self.steps
                ]
                self._render()
        finally:
            dialog.deleteLater()

    def _remove(self):
        key = self._selected()
        if key:
            self.positions = self.current_positions()
            self.positions.pop(key, None)
            self.steps = [
                replace(s, depends_on=tuple(d for d in s.depends_on if d != key))
                for s in self.steps
                if s.step_id != key
            ]
            self._render()

    def _arrange(self):
        self.steps = list(order_steps(self.steps))
        self.positions = {}
        self._render()
        self.canvas.fit_graph()

    def _accept(self):
        ordered = self._validate()
        if ordered is not None:
            self.steps = list(ordered)
            self.positions = self.current_positions()
            self.accept()
