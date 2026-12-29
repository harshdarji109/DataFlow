"""Modal dialogs for configuring workflow nodes and collecting run credentials."""

from uuid import uuid4

from PySide6.QtWidgets import QInputDialog, QLineEdit, QMessageBox

from dataflow.engine.pipeline import Step
from dataflow.engine.workflow import Node, evaluate
from dataflow.storage.sources import SourceStore
from dataflow.ui.step_dialog import StepDialog


def pick_option(parent, title, options, current=None):
    """Prompt the user to select an item from ``(label, value)`` pairs."""
    if not options:
        raise ValueError("Add the required upstream nodes or registered sources first.")
    names = [name for name, _ in options]
    index = next((i for i, (_, value) in enumerate(options) if value == current), 0)
    chosen, ok = QInputDialog.getItem(parent, "Workflow node", title, names, index, False)
    return options[names.index(chosen)][1] if ok else None


def configure_workflow_node(parent, project, nodes, kind, old=None):
    """Open prompts/StepDialog to create or edit a workflow ``Node``."""
    name, ok = QInputDialog.getText(
        parent, "Workflow node", "Node name", text=old.name if old else kind.title()
    )
    if not ok:
        return None
    node_id = old.node_id if old else uuid4().hex
    params = dict(old.params) if old else {}
    inputs = []
    if kind == "source":
        sources = SourceStore(project).list_sources()
        source_id = pick_option(
            parent,
            "Registered source",
            [(f"{s.title} - {s.source_id[:8]}", s.source_id) for s in sources],
            params.get("source_id"),
        )
        if source_id is None:
            return None
        follow = pick_option(
            parent,
            "Source revision",
            [("Pin current revision", False), ("Follow latest saved source", True)],
            params.get("follow_latest", False),
        )
        if follow is None:
            return None
        params = {"source_id": source_id, "follow_latest": follow}
    else:
        options = [
            (f"{n.name} - {n.node_id[:6]}", n.node_id)
            for n in nodes
            if n.node_id != node_id and n.kind not in ("output", "destination")
        ]
        count = 2 if kind in ("join", "append") else 1
        if kind == "append":
            count, ok = QInputDialog.getInt(
                parent,
                "Append",
                "Number of inputs",
                max(2, len(old.inputs) if old else 2),
                2,
                100,
            )
            if not ok:
                return None
        for index in range(count):
            prior = old.inputs[index] if old and index < len(old.inputs) else None
            input_id = pick_option(
                parent,
                f"Input {index + 1}",
                [(n, key) for n, key in options if key not in inputs],
                prior,
            )
            if input_id is None:
                return None
            inputs.append(input_id)
        if kind in ("rule", "join"):
            by_id = {n.node_id: n for n in nodes}
            ancestors = set()

            def visit(key):
                if key in ancestors:
                    return
                ancestors.add(key)
                for upstream in by_id[key].inputs:
                    visit(upstream)

            for key in inputs:
                visit(key)
            schemas = evaluate(
                project,
                [n for n in nodes if n.node_id in ancestors],
                schema_only=True,
                require_outputs=False,
            )
            if kind == "rule":
                dialog = StepDialog(
                    schemas[inputs[0]].dataset.columns,
                    Step.from_dict(params["step"]) if "step" in params else None,
                    parent,
                )
                try:
                    if not dialog.exec():
                        return None
                    params = {"step": dialog.result_step.to_dict()}
                finally:
                    dialog.deleteLater()
            else:
                left, right = [schemas[key].dataset.columns for key in inputs]
                left_key = pick_option(
                    parent,
                    "Left join key",
                    [(c, c) for c in left],
                    (params.get("left_keys") or [None])[0],
                )
                if left_key is None:
                    return None
                right_key = pick_option(
                    parent,
                    "Right join key",
                    [(c, c) for c in right],
                    (params.get("right_keys") or [None])[0],
                )
                if right_key is None:
                    return None
                mode = pick_option(
                    parent,
                    "Join mode",
                    [(c, c) for c in ("left", "inner", "right", "full")],
                    params.get("mode"),
                )
                if mode is None:
                    return None
                params = {"left_keys": [left_key], "right_keys": [right_key], "mode": mode}
    if kind == "destination":
        from dataflow.storage.connections import ConnectionStore

        connections = ConnectionStore(project).list()
        profile_id = pick_option(
            parent,
            "Saved destination connection",
            [(p.name + " - " + p.connection_id[:6], p.connection_id) for p in connections],
            params.get("connection_id"),
        )
        if profile_id is None:
            return None
        profile = next(p for p in connections if p.connection_id == profile_id)
        schema, ok = QInputDialog.getText(
            parent,
            "Destination",
            "Schema",
            text=params.get("schema", "public" if profile.kind == "PostgreSQL" else "main"),
        )
        if not ok:
            return None
        table, ok = QInputDialog.getText(
            parent, "Destination", "Table", text=params.get("table", "")
        )
        if not ok:
            return None
        append = pick_option(
            parent,
            "Publication mode",
            [("New table", False), ("Append to existing table", True)],
            params.get("append", False),
        )
        if append is None:
            return None
        params = {
            "connection_id": profile_id,
            "schema": schema,
            "table": table,
            "append": append,
        }
    return Node(
        node_id, kind, name.strip(), tuple(inputs), params, old.position if old else None
    )


def collect_run_passwords(parent, project, nodes):
    """Confirm database destinations and collect session PostgreSQL passwords."""
    from dataflow.storage.connections import ConnectionStore

    profiles = {p.connection_id: p for p in ConnectionStore(project).list()}
    passwords = {}
    destinations = [n for n in nodes if n.kind == "destination"]
    if (
        destinations
        and QMessageBox.question(
            parent,
            "Publish workflow destinations",
            "Run the configured database publications after saving local outputs?",
        )
        != QMessageBox.StandardButton.Yes
    ):
        return None
    for node in destinations:
        profile = profiles.get(node.params["connection_id"])
        if profile and profile.kind == "PostgreSQL" and profile.connection_id not in passwords:
            password, ok = QInputDialog.getText(
                parent,
                "Database credentials",
                f"Password for {profile.name}",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return None
            passwords[profile.connection_id] = password
    return passwords
