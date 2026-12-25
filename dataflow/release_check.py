"""Standalone acceptance check used by both source and frozen builds."""

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from dataflow import __version__
from dataflow.engine.bulk_import import bulk_origin, inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.dataset import load_dataset
from dataflow.engine.dataset_diff import choices, compare
from dataflow.engine.demo import attendance_steps, resource_samples, sales_steps
from dataflow.engine.joins import join_sources, save_join
from dataflow.engine.lineage import trace_run
from dataflow.engine.profiling import profile_dataset
from dataflow.engine.quality_assistant import suggestions
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.engine.scheduler import execute_due
from dataflow.engine.schema_guard import inspect_schema
from dataflow.engine.sql_workspace import query_datasets, run_query
from dataflow.reports.exporters import export_run
from dataflow.reports.quality_report import export_quality
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore


def release_check(app, report_path=None):
    from dataflow.ui.main_window import MainWindow

    report = {"version": __version__, "checks": {}, "status": "failed"}
    checks = report["checks"]
    try:
        with TemporaryDirectory(prefix="dataflow-release-") as folder:
            root = Path(folder)
            catalog = ProjectStore(root / "catalog.sqlite")
            project = catalog.create_project("Release acceptance", "", root / "projects")
            sources = {}
            for name in ("sales.csv", "attendance.xlsx", "order_details.json"):
                path = root / name
                shutil.copyfile(resource_samples() / name, path)
                opts = ReadOptions(sheet="Attendance") if path.suffix == ".xlsx" else ReadOptions()
                preview = preview_dataset(path, opts)
                sources[name] = SourceStore(project).save(
                    path, opts, fingerprint(path), preview.columns
                )
            sales = sources["sales.csv"]
            versions = PipelineStore(project)
            version = versions.save("Sales", sales.source_id, sales_steps())
            run = execute(project, version.version_id)
            store = AnalyticsStore(project)
            assert (run.status, run.input_count, run.accepted, run.excluded) == (
                "completed",
                6,
                4,
                2,
            ), run.error
            assert sum(r[-1] for r in store.clean(run.run_id)) == 430000
            checks["sales"] = "6 input; 4 accepted; 2 excluded; INR 4300"
            attendance = versions.save(
                "Attendance", sources["attendance.xlsx"].source_id, attendance_steps()
            )
            result = execute(project, attendance.version_id)
            assert (result.status, result.accepted, result.excluded) == ("completed", 3, 2), (
                result.error
            )
            checks["attendance"] = "XLSX 5 input; 3 accepted; 2 excluded"
            copy = root / "sales-copy.csv"
            shutil.copyfile(sales.path, copy)
            combined = publish_bulk(project, plan_bulk(inspect_bulk([
                (sales.path, ReadOptions()), (copy, ReadOptions()),
            ])), "Release batch")
            assert len(load_dataset(combined.path).rows) == 12
            assert bulk_origin(project, combined.source_id, 7)["source_row"] == 1
            checks["bulk_import"] = "2 files; 12 rows; source origins retained"
            tables = query_datasets(project)
            sql_run = next(table for table in tables if table.identifier == run.run_id)
            sql_result = run_query(project, (sql_run.key,), f'SELECT SUM("Revenue paise") FROM "{sql_run.alias}"')
            assert sql_result.rows[0][0] == 430000
            checks["sql_workspace"] = "isolated SELECT returned 430,000 paise"
            changed = root / "schema-change.csv"
            changed.write_text("Order ID,Product,Units\nO101,Mouse,2\n", encoding="utf-8")
            schema_report = inspect_schema(project, sales, changed)
            assert any(i.compatibility == "Breaking" for i in schema_report.impacts)
            assert {c.column for c in schema_report.changes if c.kind == "Removed"} == {"Quantity", "Unit price"}
            checks["schema_guard"] = "removed columns and affected pipeline detected"
            assert suggestions(profile_dataset(sales.path, sales.options))
            scores = store.quality_scores(run.run_id)
            assert scores and scores["before"]["rows"] == 6 and scores["after"]["rows"] == 4
            checks["data_quality"] = "rule suggestions and before/after quality scores recorded"
            time_file = root / "history.csv"
            time_file.write_text("ID,Value\n001,10\n002,20\n", encoding="utf-8")
            history_source = SourceStore(project).save(time_file, ReadOptions(), fingerprint(time_file), ("ID", "Value"))
            history = RevisionStore(project)
            first = history.capture(history_source.source_id, enable=True)
            time_file.write_text("ID,Value\n001,15\n003,30\n", encoding="utf-8")
            SourceStore(project).save(time_file, ReadOptions(), fingerprint(time_file), ("ID", "Value"), source_id=history_source.source_id)
            second = next(r for r in history.list(history_source.source_id) if r.revision_id != first.revision_id)
            available = {choice.identifier: choice for choice in choices(project)}
            comparison = compare(project, available[first.revision_id], available[second.revision_id], "ID")
            assert comparison.counts == {"Modified": 1, "Removed": 1, "Added": 1}
            assert fingerprint(history.restore(first.revision_id).path) == first.source.fingerprint
            checks["datatime"] = "two managed revisions compared and restored"
            for ext in ("csv", "xlsx", "parquet"):
                output = export_run(store, run.run_id, root / f"clean-sales.{ext}")
                assert output.stat().st_size > 0
                if ext == "parquet":
                    assert len(load_dataset(output).rows) == 4
            export_quality(store, run.run_id, root / "quality.html")
            checks["exports"] = "CSV, XLSX, Parquet and HTML"
            trace = trace_run(project, run.run_id, 3)
            assert trace.detailed and trace.origins[0].row == 3 and any(event[1] == "Derived" for event in trace.changes)
            assert len(trace.exports) == 4
            checks["data_lineage"] = "source row, field changes and export events traced"
            right = sources["order_details.json"]
            joined = join_sources(sales, right, ["Order ID"], ["Order ID"], "full")
            assert (joined.matched, len(joined.dataset.rows), len(joined.issues)) == (3, 5, 5)
            save_join(project, joined, sales, right, ["Order ID"], ["Order ID"], "full")
            checks["join"] = "3 matched; 5 output; 5 issues"
            ScheduleStore(project).save(version.version_id, datetime.now(UTC))
            assert execute_due(project)[0] == "completed"
            checks["schedule"] = "completed with persisted history"
            from dataflow.engine.workflow import Node
            from dataflow.storage.connections import Connection, ConnectionStore, inspect_tables
            from dataflow.storage.workflows import WorkflowStore
            nodes = [
                Node("sales", "source", "Sales", params={"source_id": sales.source_id}),
                Node("details", "source", "Details", params={"source_id": right.source_id}),
                Node("join", "join", "Join", ("sales", "details"),
                     {"left_keys": ["Order ID"], "right_keys": ["Order ID"], "mode": "full"}),
                Node("out", "output", "Results", ("join",)),
            ]
            workflow = WorkflowStore(project).save("Release workflow", nodes)
            _, previews, outputs = WorkflowStore(project).run(workflow.version_id)
            assert previews["join"].log["matched"] == 3 and outputs["out"]["rows"] == 5
            ScheduleStore(project, workflow=True).save(workflow.version_id, datetime.now(UTC))
            assert execute_due(project)[0] == "completed"
            checks["workflow"] = "two inputs, join, managed output and scheduled workflow"
            db_path = root / "live.sqlite"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("CREATE TABLE demo (ID TEXT, Value TEXT)")
                db.execute("INSERT INTO demo VALUES ('001','Test')")
            connections = ConnectionStore(project)
            profile = connections.save(Connection("Live", "SQLite", str(db_path)))
            assert ("main", "demo") in inspect_tables(profile)
            snapshot, count = connections.extract(profile, "main", "demo")
            assert count == 1 and connections.publish(profile, "main", "destination", snapshot) == 1
            import psycopg
            assert psycopg.pq.__impl__ == "binary"
            checks["database_connectors"] = "SQLite read-only snapshot and transactional destination; PostgreSQL binary driver loaded"
            from dataflow.storage.dashboards import Dashboard, DashboardStore, calculate, drilldown
            from dataflow.storage.triggers import FileTrigger, TriggerStore
            dashboard = DashboardStore(project).save(Dashboard(
                "Release analytics", run.run_id, group="Product", measure="Revenue paise",
                operation="sum", chart="column", filters=(("Product", "Mouse"),),
            ))
            analytics = calculate(project, dashboard)
            assert analytics.aggregate == 250000 and analytics.matched == 2
            assert drilldown(project, dashboard)[2] == 2
            assert DashboardStore(ProjectStore.read_project(project.database_path)).list()[0].name == dashboard.name
            checks["dashboards"] = "saved filtered dashboard, exact decimal aggregation and drill-down"
            incoming = root / "incoming.csv"
            shutil.copyfile(sales.path, incoming)
            now = datetime.now(UTC)
            TriggerStore(project).save(FileTrigger(version.version_id, sales.source_id, str(incoming),
                                                  stable_seconds=2, report="html"))
            assert execute_due(project, now) is None
            triggered = execute_due(project, now + timedelta(seconds=3))
            assert triggered[0] == "completed" and store.get(triggered[1]).accepted == 4
            assert execute_due(project, now + timedelta(seconds=6)) is None
            assert len(TriggerStore(project).history()) == 1
            checks["file_automation"] = "stable incoming revision processed once, scheduled HTML report saved"
            pdf = export_quality(store, run.run_id, root / "quality.pdf", dashboard=dashboard)
            assert pdf.read_bytes().startswith(b"%PDF") and pdf.stat().st_size > 5000
            checks["pdf_reports"] = "paginated quality PDF with filtered chart"
            window = MainWindow(catalog, root / "projects")
            window.show()
            app.processEvents()
            assert window.isVisible() and window.windowTitle() == "DataFlow"
            window.close()
            app.processEvents()
            checks["ui"] = "isolated desktop window opened and closed"
        report["status"] = "passed"
    except Exception as exc:  # noqa: BLE001 - acceptance report boundary
        report["error"] = str(exc) or type(exc).__name__
    result = json.dumps(report, indent=2, ensure_ascii=False)
    if report_path:
        Path(report_path).write_text(result + "\n", encoding="utf-8")
    print(result)
    return 0 if report["status"] == "passed" else 1
