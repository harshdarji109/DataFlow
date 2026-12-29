# DataFlow

DataFlow is a Windows desktop app for cleaning and validating tabular data. Import
local files, save a pipeline, and review which rows passed and why others were
excluded. Projects and run results stay on your device.

## Try the Windows app

Download **DataFlow-Windows-x64** from a successful [Windows build](https://github.com/harshdarji109/DataFlow/actions/workflows/windows.yml).
Extract the artifact, then extract `DataFlow-Windows-x64.zip`. Open
`DataFlow.exe` with the `_internal` folder beside it. The package includes its
Python runtime.

On **Overview**, choose **Try sample project**. DataFlow creates a local sales
workspace and opens **Run history**. The sample produces six input rows, four
accepted rows, and two exclusions. Open the run in **Analytics Studio** to explore the
results, or return to **Overview** and choose **Review excluded rows**.

## Work with your own data

1. In **Projects**, create a workspace or open an existing `project.sqlite`.
   The default parent folder is `Documents\DataFlow`.
2. In **Import data**, preview and save a CSV, XLSX, flat JSON, Parquet, or SQLite
   source. Use **Bulk import** to append CSV and Excel files into a reusable
   managed source with column mappings and row origins. Keep external source
   files available at their saved paths.
3. In **Data profile**, scan a source for missing values, duplicates, and type
   conflicts. In **Dataset joins**, combine two saved sources by matching keys.
4. In **Pipelines**, preview your rules and save a version. Run it from
   **Run history**, or assign a start time in **Automation** and run DataFlow or its headless worker.
5. Inspect accepted rows, review records, and step logs in **Run history**.
   **Analytics Studio** summarizes accepted rows. **Reports & exports** saves data as
   CSV, XLSX, or Parquet, and quality reports as HTML or PDF.
6. Use **SQL Workspace** to select saved sources and completed runs, write
   read-only SELECT queries, save queries and export their bounded results.
7. Use **SchemaGuard** to compare a candidate source schema with a saved source
   and see pipeline and schedule impact. The **Data Quality assistant** in
   Data profile scores completeness, type validity and exact-row uniqueness
   and lets you review suggested rules in a new pipeline draft.
8. Use **DataTime** to capture source revisions, compare datasets and restore a
   revision or completed result as a new source. **Data Lineage** traces run
   rows through inputs, processing changes and recorded exports.
9. Open **Pipeline Studio** to build multi-source workflows with rules, joins,
   append nodes and managed outputs. Use **Data Connect** to inspect PostgreSQL,
   SQLite and DuckDB databases, extract snapshots and publish datasets.
10. Save filtered dashboards in **Analytics Studio**, with KPI cards, charts,
    drill-down and report export. Use **Automation** to watch incoming files
    or folders, retry eligible failures and schedule reports. Run the optional
    headless worker when the desktop window is closed.

See the [user guide](docs/user_guide.md) for supported inputs, source versioning,
scheduling, exports, and recovery.

## Develop and test

Use 64-bit Python 3.12–3.14 on Windows. Double-click `Setup-DataFlow.cmd` to prepare the
virtual environment, install pinned dependencies, run checks, and open the app.
Setup uses WinGet if Python is missing. Installing missing dependencies requires
internet access.

After setup, double-click `Run-DataFlow.cmd` or run the app from PowerShell.

```powershell
.\.venv\Scripts\python.exe main.py
```

Run these checks from the repository root.

```powershell
.\.venv\Scripts\python.exe main.py --check-environment
.\.venv\Scripts\python.exe main.py --smoke-test
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
```

Use `Verify-StageC.cmd` for the sample pipelines and engine tests,
`Verify-StageD.cmd` for desktop pipeline tests, and `Verify-StageE.cmd` for joins,
graph editing, scheduling, and analytics checks. `Verify-DataFlow-Native.cmd`
runs the full verification and writes `native-verification.log`.
`Benchmark-DataFlow.cmd` runs synthetic workloads of 600, 6,000, and 30,000 rows
and writes `benchmarks/results.json`.

## Build the Windows package

Close the packaged app and run `Build-DataFlow.cmd`. The build packages the app
with PyInstaller, extracts the ZIP to a temporary folder, and checks that the
extracted executable can launch and process the sample workflows. A passing
build refreshes both `dist\DataFlow\DataFlow.exe` and
`dist\DataFlow-Windows-x64.zip`.

See `build-release.log` and `dist\release-check.json` for results. If Windows
rejects a long staging path, set `DATAFLOW_STAGING_ROOT` to a shorter writable
folder or pass `-StagingRoot` to `build-release.ps1`.

## Project structure

| Path | Contents |
| --- | --- |
| `main.py`, `dataflow/app.py` | App entry point, startup, and diagnostics |
| `dataflow/ui/` | PySide6 desktop pages and dialogs |
| `dataflow/engine/` | Readers, profiling, rules, pipeline execution, and scheduling |
| `dataflow/storage/` | SQLite project metadata and DuckDB run results |
| `dataflow/reports/` | Dataset exports and HTML/PDF quality and analytics reports |
| `samples/`, `tests/` | Synthetic inputs and automated checks |

For implementation details, see the [architecture](docs/architecture.md),
[rule and pipeline API](docs/stage_c_engine.md),
[desktop workflow](docs/stage_d_workflow.md), and
[joins, graphs, and schedules](docs/stage_e_advanced.md).
The [development history](docs/development_status.md),
[project report](docs/project_report.md), and [demo notes](docs/demo_viva.md)
cover the academic deliverables.
