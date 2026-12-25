"""Self-contained escaped HTML quality report for a completed run."""

import json
from html import escape
from pathlib import Path

from dataflow.reports.dashboard_report import STYLE, dashboard_section, table
from dataflow.reports.exporters import _protect, atomic_output
from dataflow.storage.metadata import ProjectError


def export_quality(
    store, run_id, destination, *, overwrite=False, comparison_run_id=None, dashboard=None
):
    run = store.get(run_id)
    _protect(store, run, destination)
    suffix = Path(destination).suffix.lower()
    if suffix not in (".html", ".pdf"):
        raise ProjectError("Quality report requires an HTML or PDF extension.")

    with store.connect() as db:
        reasons = db.execute(
            "SELECT code,excluded,count(*) FROM review_events WHERE run_id=? GROUP BY code,excluded ORDER BY code",
            [run_id],
        ).fetchall()
    logs = store.logs(run_id)
    document = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>DataFlow quality report</title>'
        + STYLE
        + "<h1>DataFlow quality report</h1>"
    )
    document += f"<p>{escape(run.name)} · version {run.version_no} · {escape(run.source)}</p><p>Run {escape(run.run_id)} · {escape(run.ended_at or '')}</p>"
    document += table(
        ("Input", "Accepted", "Excluded", "Flagged rows"),
        [(run.input_count, run.accepted, run.excluded, run.flagged)],
    )
    document += "<h2>Step log</h2>" + table(
        ("Step", "Operation", "Status", "In", "Out", "Excluded", "Flags", "Filtered", "ms"),
        [(*row[:8], f"{row[8]:.2f}") for row in logs],
    )
    document += "<h2>Accepted column quality</h2>" + table(
        ("Column", "Storage type", "Missing cells", "Distinct values"), store.quality(run_id)
    )
    scores = store.quality_scores(run_id)
    if scores:
        document += (
            "<h2>Before and after quality</h2>"
            + table(
                ("Stage", "Score (%)", "Rows", "Columns"),
                [
                    (
                        stage.title(),
                        f"{data['score']:.1f}" if data["score"] is not None else "N/A",
                        data["rows"],
                        data["columns"],
                    )
                    for stage, data in scores.items()
                ],
            )
            + table(
                ("Stage", "Component", "Passing", "Total", "Weight"),
                [
                    (stage.title(), c["name"], c["passed"], c["total"], c["weight"])
                    for stage, data in scores.items()
                    for c in data["components"]
                ],
            )
        )
    with store.connect() as db:
        source = json.loads(
            db.execute("SELECT source_json FROM runs WHERE run_id=?", [run_id]).fetchone()[0]
        )
        lineage = db.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name='field_changes'"
        ).fetchone()
        changes = (
            db.execute(
                "SELECT kind,count(*) FROM field_changes WHERE run_id=? GROUP BY kind ORDER BY kind",
                [run_id],
            ).fetchall()
            if lineage
            else []
        )
    document += "<h2>Source and lineage</h2>" + table(
        ("Field", "Value"),
        [
            ("Source ID", source.get("source_id", "")),
            ("Input path", source.get("path", "")),
            ("Fingerprint", source.get("fingerprint", "")),
            ("Input columns", ", ".join(source.get("columns", []))),
            ("Accepted columns", ", ".join(run.columns)),
        ],
    )
    if changes:
        document += table(("Transformation", "Recorded events"), changes)
    if comparison_run_id:
        baseline = store.get(comparison_run_id)
        if baseline.status != "completed":
            raise ProjectError("Comparison requires a completed run.")
        document += (
            "<h2>Run comparison</h2><p>"
            + escape(f"{baseline.name} v{baseline.version_no} - {baseline.run_id}")
            + "</p>"
        )
        document += table(
            ("Metric", "Baseline", "Current", "Change"),
            [
                (name, old, new, new - old)
                for name, old, new in (
                    ("Input", baseline.input_count, run.input_count),
                    ("Accepted", baseline.accepted, run.accepted),
                    ("Excluded", baseline.excluded, run.excluded),
                    ("Flagged", baseline.flagged, run.flagged),
                )
            ],
        )
        old_scores = store.quality_scores(baseline.run_id)
        if old_scores and scores:
            document += table(
                ("Quality stage", "Baseline (%)", "Current (%)"),
                [
                    (
                        k,
                        f"{v['score']:.1f}" if v["score"] is not None else "N/A",
                        f"{scores[k]['score']:.1f}"
                        if k in scores and scores[k]["score"] is not None
                        else "N/A",
                    )
                    for k, v in old_scores.items()
                ],
            )
        from dataflow.engine.schema_guard import compare_columns

        with store.connect() as db:
            baseline_source = json.loads(
                db.execute(
                    "SELECT source_json FROM runs WHERE run_id=?", [baseline.run_id]
                ).fetchone()[0]
            )
        before_schema, _ = compare_columns(
            baseline_source.get("columns", []), source.get("columns", [])
        )
        document += "<h2>Input schema differences</h2>" + table(
            ("Change", "Column", "Detail"), [(c.kind, c.column, c.detail) for c in before_schema]
        )
        schema, _ = compare_columns(baseline.columns, run.columns)
        document += "<h2>Output schema differences</h2>" + table(
            ("Change", "Column", "Detail"), [(c.kind, c.column, c.detail) for c in schema]
        )
    if dashboard is not None:
        if dashboard.target_type != "run" or dashboard.target_id != run_id:
            raise ProjectError("Choose a dashboard linked to this run.")
        document += dashboard_section(store.project, dashboard)
    document += (
        "<h2>Review events by reason</h2>"
        + table(("Code", "Excluded", "Events"), reasons)
        + "<p>Flagged rows may also be accepted or excluded by another step. Review event counts can exceed distinct row counts.</p></html>"
    )

    def write(path):
        if suffix == ".html":
            path.write_text(document, encoding="utf-8")
        else:
            from dataflow.reports.pdf_report import write_pdf

            write_pdf(path, document)

    output = atomic_output(destination, write, overwrite=overwrite)
    from dataflow.storage.lineage import record_export

    record_export(store, run_id, "quality report", output)
    return output
