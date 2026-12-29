"""Scheduled reports use unique run-based names and protected atomic exports."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dataflow.reports.dashboard_report import STYLE, table
from dataflow.reports.exporters import atomic_output, protect_destination
from dataflow.reports.quality_report import (
    PreparedQualityReport,
    finalize_quality_report,
    prepare_quality_report,
)
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectError
from dataflow.storage.workflows import WorkflowStore


@dataclass(frozen=True)
class PreparedScheduledReport:
    project: Any
    run_id: str
    workflow: bool
    format: str
    destination: Path
    quality: PreparedQualityReport | None = None
    document: str = ""


def prepare_scheduled_report(project, run_id, workflow, format):
    """Worker-safe preparation of scheduled HTML/PDF reports."""
    if format not in ("html", "pdf"):
        raise ProjectError("Choose HTML or PDF.")
    folder = project.workspace / "scheduled-reports"
    if folder.is_symlink() or folder.resolve().parent != project.workspace.resolve():
        raise ProjectError("Scheduled report directory is outside the project.")
    folder.mkdir(exist_ok=True)
    destination = folder / f"report-{run_id}.{format}"
    if not workflow:
        quality = prepare_quality_report(AnalyticsStore(project), run_id, destination)
        return PreparedScheduledReport(
            project=project,
            run_id=run_id,
            workflow=False,
            format=format,
            destination=destination,
            quality=quality,
        )
    record = next((r for r in WorkflowStore(project).history() if r["run_id"] == run_id), None)
    if not record or record["status"] != "completed":
        raise ProjectError("Select a completed workflow run.")
    protect_destination(project, destination)
    document = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>DataFlow workflow report</title>'
        + STYLE
        + "<h1>DataFlow workflow report</h1>"
    )
    document += table(
        ("Run", "Status", "Created"), [(run_id, record["status"], record["created_at"])]
    )
    document += "<h2>Workflow node log</h2>" + table(
        ("Node", "Type", "Input rows", "Output rows"),
        [(n["name"], n["kind"], n["rows_in"], n["rows_out"]) for n in record["logs"].values()],
    )
    document += (
        "<h2>Published outputs</h2>"
        + table(
            ("Output", "Rows", "File", "Database status"),
            [
                (o["name"], o["rows"], o["path"], o.get("publication", "Local"))
                for o in record["outputs"].values()
            ],
        )
        + "</html>"
    )
    return PreparedScheduledReport(
        project=project,
        run_id=run_id,
        workflow=True,
        format=format,
        destination=destination,
        document=document,
    )


def finalize_scheduled_report(prepared):
    """GUI-thread finalization of prepared scheduled reports (PDF rendering + atomic write)."""
    if not prepared.workflow:
        return finalize_quality_report(prepared.quality)

    def write(path):
        if prepared.format == "html":
            path.write_text(prepared.document, encoding="utf-8")
        else:
            from dataflow.reports.pdf_report import write_pdf

            write_pdf(path, prepared.document)

    return atomic_output(prepared.destination, write)


def scheduled_report(project, run_id, workflow, format):
    return finalize_scheduled_report(prepare_scheduled_report(project, run_id, workflow, format))
