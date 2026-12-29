"""Execute a typed, multi-source DAG with explicit ports and per-row origins."""

from dataclasses import asdict, dataclass, field
from time import perf_counter

import networkx as nx

from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.joins import join_datasets
from dataflow.engine.pipeline import PipelineCancelled, Step, run_pipeline
from dataflow.engine.readers import ReadOptions
from dataflow.storage.sources import SourceStore

ARITY = {
    "source": (0, 0),
    "rule": (1, 1),
    "join": (2, 2),
    "append": (2, 100),
    "output": (1, 1),
    "destination": (1, 1),
}


@dataclass(frozen=True)
class Node:
    node_id: str
    kind: str
    name: str
    inputs: tuple[str, ...] = ()
    params: dict = field(default_factory=dict)
    position: tuple[float, float] | None = None

    @classmethod
    def decode(cls, value):
        return cls(
            value["node_id"],
            value["kind"],
            value["name"],
            tuple(value["inputs"]),
            value["params"],
            tuple(value["position"]) if value.get("position") else None,
        )


@dataclass
class NodeResult:
    dataset: Dataset
    origins: dict
    log: dict


def ordered_nodes(nodes, *, require_outputs=True):
    by_id = {n.node_id: n for n in nodes}
    if not nodes or len(by_id) != len(nodes):
        raise ValueError("Add nodes with unique IDs.")
    graph = nx.DiGraph()
    graph.add_nodes_from(by_id)
    for node in nodes:
        if not node.name.strip() or node.kind not in ARITY:
            raise ValueError("Each node needs a name and a known type.")
        low, high = ARITY[node.kind]
        if not low <= len(node.inputs) <= high or len(set(node.inputs)) != len(node.inputs):
            raise ValueError(f"{node.name}: requires {low}–{high} distinct input connections.")
        for parent in node.inputs:
            if parent not in by_id or by_id[parent].kind in ("output", "destination"):
                raise ValueError(f"{node.name}: invalid input connection.")
            graph.add_edge(parent, node.node_id)
    if not nx.is_directed_acyclic_graph(graph):
        raise ValueError("The workflow contains a circular connection.")
    if require_outputs:
        if not any(n.kind in ("output", "destination") for n in nodes):
            raise ValueError("Add at least one output node.")
        if any(
            n.kind not in ("output", "destination") and graph.out_degree(n.node_id) == 0
            for n in nodes
        ):
            raise ValueError("Connect every terminal branch to an output.")
    return [by_id[key] for key in nx.topological_sort(graph)]


def evaluate(
    project,
    nodes,
    *,
    schema_only=False,
    require_outputs=True,
    is_cancelled=None,
    on_node=None,
    source_overrides=None,
):
    """Validate all ports and schemas before running any data transformations."""
    from dataflow.storage.lineage import _descriptor

    ordered = ordered_nodes(nodes, require_outputs=require_outputs)
    sources = {s.source_id: s for s in SourceStore(project).list_sources()}
    sources.update(source_overrides or {})

    def check_cancel():
        if is_cancelled and is_cancelled():
            raise PipelineCancelled("Workflow cancelled before publication.")

    def execute(preflight):
        results = {}
        for node in ordered:
            check_cancel()
            start = perf_counter()
            inputs = [results[key] for key in node.inputs]
            datasets = [item.dataset for item in inputs]
            params = node.params
            details = {}
            if node.kind == "source":
                source = sources.get(params.get("source_id"))
                if source is None:
                    raise ValueError(f"{node.name}: source is missing.")
                pinned = None if params.get("source_id") in (source_overrides or {}) else params.get("revision")
                descriptor = pinned or _descriptor(project, source)
                path = project.workspace / descriptor["path"]
                options = ReadOptions(**descriptor["options"])
                columns = tuple(descriptor["columns"])
                dataset = (
                    Dataset.from_rows(columns, [])
                    if preflight
                    else load_dataset(
                        path,
                        options,
                        expected_fingerprint=descriptor["fingerprint"],
                        expected_columns=columns,
                        check_cancel=check_cancel,
                    )
                )
                origins = {r.source_row: [(descriptor, r.source_row)] for r in dataset.rows}
            elif node.kind == "rule":
                step = Step.from_dict(params["step"])
                if step.depends_on:
                    raise ValueError("Rule dependencies must use workflow connections.")
                result = run_pipeline(
                    datasets[0], [step], track_changes=not preflight, is_cancelled=is_cancelled
                )
                dataset = result.clean
                origins = {r.source_row: inputs[0].origins[r.source_row] for r in dataset.rows}
                details = {
                    "steps": [asdict(log) for log in result.step_logs],
                    "review": [asdict(item) for item in result.review],
                    "changes": [asdict(item) for item in result.field_changes or ()],
                }
            elif node.kind == "append":
                columns = datasets[0].columns
                if any(d.columns != columns for d in datasets):
                    raise ValueError(f"{node.name}: append requires identical ordered columns.")
                dataset = Dataset.from_rows(columns, (r.values for d in datasets for r in d.rows))
                links = [item.origins[r.source_row] for item in inputs for r in item.dataset.rows]
                origins = {r.source_row: link for r, link in zip(dataset.rows, links, strict=True)}
            elif node.kind == "join":
                joined = join_datasets(
                    *datasets, params["left_keys"], params["right_keys"], params.get("mode", "left")
                )
                dataset = joined.dataset
                origins = {}
                for row in dataset.rows:
                    origins[row.source_row] = [
                        link
                        for item, value in zip(inputs, row.values[-2:], strict=True)
                        if value
                        for link in item.origins[int(value)]
                    ]
                details = {"matched": joined.matched, "issues": [asdict(i) for i in joined.issues]}
            else:
                dataset, origins = datasets[0], inputs[0].origins
                if node.kind == "destination":
                    from dataflow.storage.connections import ConnectionStore

                    profile = next(
                        (
                            p
                            for p in ConnectionStore(project).list()
                            if p.connection_id == params.get("connection_id")
                        ),
                        None,
                    )
                    if profile is None:
                        raise ValueError(f"{node.name}: destination connection is missing.")
                    revision = params.get("connection_revision")
                    if revision and {"sslmode": "prefer", **revision} != {
                        "sslmode": "prefer",
                        **asdict(profile),
                    }:
                        raise ValueError(
                            f"{node.name}: connection profile changed. Review and save a new version."
                        )
                    if not params.get("schema") or not params.get("table"):
                        raise ValueError(f"{node.name}: specify the destination schema and table.")
            results[node.node_id] = NodeResult(
                dataset,
                origins,
                {
                    "name": node.name,
                    "kind": node.kind,
                    "rows_in": [len(d.rows) for d in datasets],
                    "rows_out": len(dataset.rows),
                    "columns": list(dataset.columns),
                    "elapsed_ms": (perf_counter() - start) * 1000,
                    **details,
                },
            )
            if not preflight and on_node:
                on_node(node.node_id, results[node.node_id].log)
        return results

    schemas = execute(True)
    return schemas if schema_only else execute(False)
