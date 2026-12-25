"""Standalone acceptance check used by both source and frozen builds."""

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from dataflow import __version__
from dataflow.engine.bulk_import import bulk_origin, inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import attendance_steps, resource_samples, sales_steps
from dataflow.engine.joins import join_sources, save_join
from dataflow.engine.readers import ReadOptions, fingerprint, preview_dataset
from dataflow.engine.runner import execute
from dataflow.engine.scheduler import execute_due
from dataflow.engine.sql_workspace import query_datasets, run_query
from dataflow.reports.exporters import export_run
from dataflow.reports.quality_report import export_quality
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.schedules import ScheduleStore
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
            for ext in ("csv", "xlsx", "parquet"):
                output = export_run(store, run.run_id, root / f"clean-sales.{ext}")
                assert output.stat().st_size > 0
                if ext == "parquet":
                    assert len(load_dataset(output).rows) == 4
            export_quality(store, run.run_id, root / "quality.html")
            checks["exports"] = "CSV, XLSX, Parquet and HTML"
            right = sources["order_details.json"]
            joined = join_sources(sales, right, ["Order ID"], ["Order ID"], "full")
            assert (joined.matched, len(joined.dataset.rows), len(joined.issues)) == (3, 5, 5)
            save_join(project, joined, sales, right, ["Order ID"], ["Order ID"], "full")
            checks["join"] = "3 matched; 5 output; 5 issues"
            ScheduleStore(project).save(version.version_id, datetime.now(UTC))
            assert execute_due(project)[0] == "completed"
            checks["schedule"] = "completed with persisted history"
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
