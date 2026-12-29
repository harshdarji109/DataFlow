"""Self-contained escaped HTML quality report for a completed run."""

import json
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from dataflow.reports.dashboard_report import (
    STYLE,
    PreparedDashboardSection,
    prepare_dashboard_section,
    render_dashboard_section,
    table,
)
from dataflow.reports.exporters import _protect, atomic_output
from dataflow.storage.db_utils import duckdb_table_exists
from dataflow.storage.metadata import ProjectError

DASHBOARD_SECTION_PLACEHOLDER = "<!--DATAFLOW_DASHBOARD_SECTION_PLACEHOLDER-->"


@dataclass(frozen=True)
class PreparedQualityReport:
    store: Any
    run_id: str
    destination: Path
    suffix: str
    overwrite: bool
    document: str
    dashboard_section: PreparedDashboardSection | None = None


def prepare_quality_report(
    store, run_id, destination, *, overwrite=False, comparison_run_id=None, dashboard=None
):
    """Worker-safe preparation of a quality report using a single DuckDB read session."""
    dest_path = Path(destination)
    suffix = dest_path.suffix.lower()
    if suffix not in (".html", ".pdf"):
        raise ProjectError("Quality report requires an HTML or PDF extension.")

    with store.connect() as db:
        run = store.get(run_id, db=db)
        _protect(store, run, destination, db=db)
        reasons = db.execute(
            "SELECT code,excluded,count(*) FROM review_events WHERE run_id=? GROUP BY code,excluded ORDER BY code",
            [run_id],
        ).fetchall()
        logs = store.logs(run_id, db=db)
        quality_columns = store.quality(run_id, db=db)
        scores = store.quality_scores(run_id, db=db)
        source = json.loads(
            db.execute("SELECT source_json FROM runs WHERE run_id=?", [run_id]).fetchone()[0]
        )
        changes = (
            db.execute(
                "SELECT kind,count(*) FROM field_changes WHERE run_id=? GROUP BY kind ORDER BY kind",
                [run_id],
            ).fetchall()
            if duckdb_table_exists(db, "field_changes")
            else []
        )
        baseline_data = None
        if comparison_run_id:
            baseline = store.get(comparison_run_id, db=db)
            if baseline.status != "completed":
                raise ProjectError("Comparison requires a completed run.")
            old_scores = store.quality_scores(baseline.run_id, db=db)
            baseline_source = json.loads(
                db.execute(
                    "SELECT source_json FROM runs WHERE run_id=?", [baseline.run_id]
                ).fetchone()[0]
            )
            baseline_data = (baseline, old_scores, baseline_source)

    document = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>DataFlow quality report</title>'
        + STYLE
        + "<h1>DataFlow quality report</h1>"
    )
    document += (
        f"<p>{escape(run.name)} · version {run.version_no} · {escape(run.source)}</p>"
        f"<p>Run {escape(run.run_id)} · {escape(run.ended_at or '')}</p>"
    )
    document += table(
        ("Input", "Accepted", "Excluded", "Flagged rows"),
        [(run.input_count, run.accepted, run.excluded, run.flagged)],
    )
    document += "<h2>Step log</h2>" + table(
        ("Step", "Operation", "Status", "In", "Out", "Excluded", "Flags", "Filtered", "ms"),
        [(*row[:8], f"{row[8]:.2f}") for row in logs],
    )
    document += "<h2>Accepted column quality</h2>" + table(
        ("Column", "Storage type", "Missing cells", "Distinct values"), quality_columns
    )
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
    if baseline_data is not None:
        baseline, old_scores, baseline_source = baseline_data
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
    dashboard_prepared = None
    if dashboard is not None:
        if dashboard.target_type != "run" or dashboard.target_id != run_id:
            raise ProjectError("Choose a dashboard linked to this run.")
        dashboard_prepared = prepare_dashboard_section(store.project, dashboard)
        document += DASHBOARD_SECTION_PLACEHOLDER
    document += (
        "<h2>Review events by reason</h2>"
        + table(("Code", "Excluded", "Events"), reasons)
        + "<p>Flagged rows may also be accepted or excluded by another step. Review event counts can exceed distinct row counts.</p></html>"
    )
    return PreparedQualityReport(
        store=store,
        run_id=run_id,
        destination=dest_path,
        suffix=suffix,
        overwrite=overwrite,
        document=document,
        dashboard_section=dashboard_prepared,
    )


def finalize_quality_report(prepared):
    """GUI-thread finalization: render dashboard chart / PDF, write atomically, record export."""
    document = prepared.document
    if prepared.dashboard_section is not None:
        document = document.replace(
            DASHBOARD_SECTION_PLACEHOLDER,
            render_dashboard_section(prepared.dashboard_section),
            1,
        )

    def write(path):
        if prepared.suffix == ".html":
            path.write_text(document, encoding="utf-8")
        else:
            from dataflow.reports.pdf_report import write_pdf

            write_pdf(path, document)

    output = atomic_output(prepared.destination, write, overwrite=prepared.overwrite)
    from dataflow.storage.lineage import record_export

    record_export(prepared.store, prepared.run_id, "quality report", output)
    return output


def export_quality(
    store, run_id, destination, *, overwrite=False, comparison_run_id=None, dashboard=None
):
    prepared = prepare_quality_report(
        store,
        run_id,
        destination,
        overwrite=overwrite,
        comparison_run_id=comparison_run_id,
        dashboard=dashboard,
    )
    return finalize_quality_report(prepared)
