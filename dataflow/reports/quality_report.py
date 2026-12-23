"""Self-contained escaped HTML quality report for a completed run."""

from html import escape

from dataflow.reports.exporters import _protect, atomic_output
from dataflow.storage.metadata import ProjectError


def export_quality(store, run_id, destination, *, overwrite=False):
    run = store.get(run_id)
    _protect(store, run, destination)
    if not str(destination).lower().endswith(".html"):
        raise ProjectError("Quality report requires an .html extension.")

    def table(headers, rows):
        return (
            "<table><thead><tr>"
            + "".join(f"<th>{escape(str(h))}</th>" for h in headers)
            + "</tr></thead><tbody>"
            + "".join(
                "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>"
                for row in rows
            )
            + "</tbody></table>"
        )

    with store.connect() as db:
        reasons = db.execute(
            "SELECT code,excluded,count(*) FROM review_events WHERE run_id=? GROUP BY code,excluded ORDER BY code",
            [run_id],
        ).fetchall()
    logs = store.logs(run_id)
    document = '<!doctype html><html lang="en"><meta charset="utf-8"><title>DataFlow quality report</title><style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:24px;color:#17394a}h1,h2{color:#006e65}table{border-collapse:collapse;width:100%;margin-bottom:24px}td,th{text-align:left;padding:10px;border-bottom:1px solid #dce5eb}th{background:#e6f3ef}</style><h1>DataFlow quality report</h1>'
    document += f"<p>{escape(run.name)} · version {run.version_no} · {escape(run.source)}</p><p>Run {escape(run.run_id)} · {escape(run.ended_at or '')}</p>"
    document += table(
        ("Input", "Accepted", "Excluded", "Flagged rows"),
        [(run.input_count, run.accepted, run.excluded, run.flagged)],
    )
    document += "<h2>Step log</h2>" + table(
        ("Step", "Operation", "Status", "In", "Out", "Excluded", "Flags", "Filtered", "ms"),
        [row[:9] for row in logs],
    )
    document += "<h2>Accepted column quality</h2>" + table(
        ("Column", "Storage type", "Missing cells", "Distinct values"), store.quality(run_id)
    )
    document += (
        "<h2>Review events by reason</h2>"
        + table(("Code", "Excluded", "Events"), reasons)
        + "<p>Flagged rows may also be accepted or excluded by another step. Review event counts can exceed distinct row counts.</p></html>"
    )
    return atomic_output(
        destination, lambda path: path.write_text(document, encoding="utf-8"), overwrite=overwrite
    )
