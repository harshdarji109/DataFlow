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
from dataflow.shared import atomic_write_file
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore


def _require(condition, message):
    if not condition:
        raise RuntimeError(message)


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
            _require(
                (run.status, run.input_count, run.accepted, run.excluded)
                == ("completed", 6, 4, 2),
                run.error or "Sales pipeline counts did not match expected results.",
            )
            _require(
                sum(r[-1] for r in store.clean(run.run_id)) == 430000,
                "Sales revenue sum did not equal 430000 paise.",
            )
            checks["sales"] = "6 input; 4 accepted; 2 excluded; INR 4300"
            attendance = versions.save(
                "Attendance", sources["attendance.xlsx"].source_id, attendance_steps()
            )
            result = execute(project, attendance.version_id)
            _require(
                (result.status, result.accepted, result.excluded) == ("completed", 3, 2),
                result.error or "Attendance pipeline counts did not match expected results.",
            )
            checks["attendance"] = "XLSX 5 input; 3 accepted; 2 excluded"
            copy = root / "sales-copy.csv"
            shutil.copyfile(sales.path, copy)
            combined = publish_bulk(project, plan_bulk(inspect_bulk([
                (sales.path, ReadOptions()), (copy, ReadOptions()),
            ])), "Release batch")
            _require(
                len(load_dataset(combined.path).rows) == 12,
                "Bulk import output did not contain 12 rows.",
            )
            _require(
                bulk_origin(project, combined.source_id, 7)["source_row"] == 1,
                "Bulk import row origin mapping did not match expected source row.",
            )
            checks["bulk_import"] = "2 files; 12 rows; source origins retained"
            tables = query_datasets(project)
            sql_run = next(table for table in tables if table.identifier == run.run_id)
            sql_result = run_query(project, (sql_run.key,), f'SELECT SUM("Revenue paise") FROM "{sql_run.alias}"')
            _require(
                sql_result.rows[0][0] == 430000,
                "SQL Workspace SUM(Revenue paise) did not equal 430000.",
            )
            checks["sql_workspace"] = "isolated SELECT returned 430,000 paise"
            changed = root / "schema-change.csv"
            changed.write_text("Order ID,Product,Units\nO101,Mouse,2\n", encoding="utf-8")
            schema_report = inspect_schema(project, sales, changed)
            _require(
                any(i.compatibility == "Breaking" for i in schema_report.impacts),
                "SchemaGuard did not detect breaking pipeline impact.",
            )
            _require(
                {c.column for c in schema_report.changes if c.kind == "Removed"}
                == {"Quantity", "Unit price"},
                "SchemaGuard did not detect expected removed columns.",
            )
            checks["schema_guard"] = "removed columns and affected pipeline detected"
            _require(
                bool(suggestions(profile_dataset(sales.path, sales.options))),
                "Data Quality assistant produced no rule suggestions.",
            )
            scores = store.quality_scores(run.run_id)
            _require(
                bool(scores and scores["before"]["rows"] == 6 and scores["after"]["rows"] == 4),
                "Before/after quality scores did not match expected row counts.",
            )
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
            _require(
                comparison.counts == {"Modified": 1, "Removed": 1, "Added": 1},
                "DataTime revision comparison counts did not match.",
            )
            _require(
                fingerprint(history.restore(first.revision_id).path) == first.source.fingerprint,
                "Restored revision fingerprint did not match original revision.",
            )
            checks["datatime"] = "two managed revisions compared and restored"
            for ext in ("csv", "xlsx", "parquet"):
                output = export_run(store, run.run_id, root / f"clean-sales.{ext}")
                _require(output.stat().st_size > 0, f"Exported {ext} file was empty.")
                if ext == "parquet":
                    _require(
                        len(load_dataset(output).rows) == 4,
                        "Exported Parquet file did not contain 4 rows.",
                    )
            export_quality(store, run.run_id, root / "quality.html")
            checks["exports"] = "CSV, XLSX, Parquet and HTML"
            trace = trace_run(project, run.run_id, 3)
            _require(
                trace.detailed
                and trace.origins[0].row == 3
                and any(event[1] == "Derived" for event in trace.changes),
                "Data lineage trace did not record expected origin and derived change.",
            )
            _require(
                len(trace.exports) == 4,
                "Data lineage trace did not record all 4 exports.",
            )
            checks["data_lineage"] = "source row, field changes and export events traced"
            right = sources["order_details.json"]
            joined = join_sources(sales, right, ["Order ID"], ["Order ID"], "full")
            _require(
                (joined.matched, len(joined.dataset.rows), len(joined.issues)) == (3, 5, 5),
                "Full join counts did not match expected results.",
            )
            save_join(project, joined, sales, right, ["Order ID"], ["Order ID"], "full")
            checks["join"] = "3 matched; 5 output; 5 issues"
            ScheduleStore(project).save(version.version_id, datetime.now(UTC))
            _require(
                execute_due(project)[0] == "completed",
                "Scheduled pipeline run did not complete.",
            )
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
            _require(
                previews["join"].log["matched"] == 3 and outputs["out"]["rows"] == 5,
                "Workflow join preview or output row count did not match.",
            )
            ScheduleStore(project, workflow=True).save(workflow.version_id, datetime.now(UTC))
            _require(
                execute_due(project)[0] == "completed",
                "Scheduled workflow run did not complete.",
            )
            checks["workflow"] = "two inputs, join, managed output and scheduled workflow"
            db_path = root / "live.sqlite"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("CREATE TABLE demo (ID TEXT, Value TEXT)")
                db.execute("INSERT INTO demo VALUES ('001','Test')")
            connections = ConnectionStore(project)
            profile = connections.save(Connection("Live", "SQLite", str(db_path)))
            _require(
                ("main", "demo") in inspect_tables(profile),
                "SQLite table inspection did not list demo table.",
            )
            snapshot, count = connections.extract(profile, "main", "demo")
            _require(
                count == 1 and connections.publish(profile, "main", "destination", snapshot) == 1,
                "Database extract or publish row count did not equal 1.",
            )
            import psycopg
            _require(
                psycopg.pq.__impl__ == "binary",
                "PostgreSQL binary driver implementation was not loaded.",
            )
            checks["database_connectors"] = "SQLite read-only snapshot and transactional destination; PostgreSQL binary driver loaded"
            from dataflow.storage.dashboards import Dashboard, DashboardStore, calculate, drilldown
            from dataflow.storage.triggers import FileTrigger, TriggerStore
            dashboard = DashboardStore(project).save(Dashboard(
                "Release analytics", run.run_id, group="Product", measure="Revenue paise",
                operation="sum", chart="column", filters=(("Product", "Mouse"),),
            ))
            analytics = calculate(project, dashboard)
            _require(
                analytics.aggregate == 250000 and analytics.matched == 2,
                "Dashboard filtered aggregation did not match expected values.",
            )
            _require(
                drilldown(project, dashboard)[2] == 2,
                "Dashboard drill-down row count did not equal 2.",
            )
            _require(
                DashboardStore(ProjectStore.read_project(project.database_path)).list()[0].name == dashboard.name,
                "Dashboard could not be reloaded from project metadata.",
            )
            checks["dashboards"] = "saved filtered dashboard, exact decimal aggregation and drill-down"
            incoming = root / "incoming.csv"
            shutil.copyfile(sales.path, incoming)
            now = datetime.now(UTC)
            TriggerStore(project).save(FileTrigger(version.version_id, sales.source_id, str(incoming),
                                                  stable_seconds=2, report="html"))
            _require(
                execute_due(project, now) is None,
                "Unstabilized file trigger ran prematurely.",
            )
            triggered = execute_due(project, now + timedelta(seconds=3))
            _require(
                triggered is not None
                and triggered[0] == "completed"
                and store.get(triggered[1]).accepted == 4,
                "File trigger did not complete with 4 accepted rows.",
            )
            _require(
                execute_due(project, now + timedelta(seconds=6)) is None,
                "Already processed file trigger ran a second time.",
            )
            _require(
                len(TriggerStore(project).history()) == 1,
                "File trigger history did not contain exactly 1 entry.",
            )
            checks["file_automation"] = "stable incoming revision processed once, scheduled HTML report saved"
            pdf = export_quality(store, run.run_id, root / "quality.pdf", dashboard=dashboard)
            _require(
                pdf.read_bytes().startswith(b"%PDF") and pdf.stat().st_size > 5000,
                "Generated quality PDF report was invalid or unexpectedly small.",
            )
            checks["pdf_reports"] = "paginated quality PDF with filtered chart"
            window = MainWindow(catalog, root / "projects")
            window.show()
            app.processEvents()
            _require(
                window.isVisible() and window.windowTitle() == "DataFlow",
                "Desktop MainWindow failed to display with title 'DataFlow'.",
            )
            window.close()
            app.processEvents()
            checks["ui"] = "isolated desktop window opened and closed"
        report["status"] = "passed"
    except Exception as exc:  # noqa: BLE001 - acceptance report boundary
        report["error"] = str(exc) or type(exc).__name__
    result = json.dumps(report, indent=2, ensure_ascii=False)
    if report_path:
        target = Path(report_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_file(
            target,
            lambda temp: temp.write_text(result + "\n", encoding="utf-8"),
            overwrite=True,
        )
    print(result)
    return 0 if report["status"] == "passed" else 1
