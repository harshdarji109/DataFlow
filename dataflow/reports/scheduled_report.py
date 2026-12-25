"""Scheduled reports use unique run-based names and protected atomic exports."""

from dataflow.reports.dashboard_report import STYLE, table
from dataflow.reports.exporters import atomic_output, protect_destination
from dataflow.reports.quality_report import export_quality
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectError
from dataflow.storage.workflows import WorkflowStore


def scheduled_report(project, run_id, workflow, format):
    if format not in ("html", "pdf"):
        raise ProjectError("Choose HTML or PDF.")
    folder = project.workspace / "scheduled-reports"
    if folder.resolve().parent != project.workspace.resolve():
        raise ProjectError("Scheduled report directory is outside the project.")
    folder.mkdir(exist_ok=True)
    destination = folder / f"report-{run_id}.{format}"
    if not workflow:
        return export_quality(AnalyticsStore(project), run_id, destination)
    record = next((r for r in WorkflowStore(project).history() if r["run_id"] == run_id), None)
    if not record or record["status"] != "completed":
        raise ProjectError("Select a completed workflow run.")
    protect_destination(project, destination)
    document = "<!doctype html><html>" + STYLE + "<h1>DataFlow workflow report</h1>"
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

    def write(path):
        if format == "html":
            path.write_text(document, encoding="utf-8")
        else:
            from dataflow.reports.pdf_report import write_pdf

            write_pdf(path, document)

    return atomic_output(destination, write)
