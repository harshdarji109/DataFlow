"""Interactive workflow node item and scene rendering helpers."""

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsRectItem, QGraphicsSimpleTextItem

from dataflow.engine.workflow import ordered_nodes
from dataflow.ui.theme import WORKFLOW_EDGE_COLOR, WORKFLOW_NODE_BORDER, WORKFLOW_NODE_FILL


class WorkflowItem(QGraphicsRectItem):
    """Draggable, selectable graphics node representing one workflow step."""

    def __init__(self, node, moved):
        super().__init__(0, 0, 175, 56)
        self.node_id = node.node_id
        self.moved = moved
        self.setBrush(QColor(WORKFLOW_NODE_FILL))
        self.setPen(QPen(QColor(WORKFLOW_NODE_BORDER)))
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


def update_workflow_edges(scene, items, edges):
    """Reposition edge lines between parent and child items and update scene bounds."""
    for line, parent, child in edges:
        start = items[parent].pos() + QPointF(175, 28)
        end = items[child].pos() + QPointF(0, 28)
        line.setLine(start.x(), start.y(), end.x(), end.y())
    scene.setSceneRect(scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))


def render_workflow_graph(scene, nodes, on_moved):
    """Clear and repopulate ``scene`` with ``WorkflowItem`` nodes and dependency edges."""
    scene.clear()
    items = {}
    edges = []
    if nodes:
        levels, counts = {}, {}
        edge_pen = QPen(QColor(WORKFLOW_EDGE_COLOR), 2)
        for node in ordered_nodes(nodes, require_outputs=False):
            level = 1 + max((levels[p] for p in node.inputs), default=-1)
            levels[node.node_id] = level
            lane = counts.get(level, 0)
            counts[level] = lane + 1
            item = WorkflowItem(node, on_moved)
            scene.addItem(item)
            items[node.node_id] = item
            item.setPos(*(node.position or (level * 205, lane * 80)))
            for parent in node.inputs:
                line = scene.addLine(0, 0, 0, 0, edge_pen)
                edges.append((line, parent, node.node_id))
    update_workflow_edges(scene, items, edges)
    return items, edges
