# DataFlow

Automated Data Engineering & Analytics Platform for Windows.

## Try DataFlow

Open the [Windows build workflow](https://github.com/harshdarji109/DataFlow/actions/workflows/windows.yml)
and download **DataFlow-Windows-x64** from a successful run’s artifacts. Extract
the artifact and then `DataFlow-Windows-x64.zip`. Open `DataFlow.exe` inside the
extracted DataFlow folder. The packaged app runs without a Python installation.

On the Overview page, choose **Try sample project**. DataFlow creates a local
sales workspace and opens Run history. Expect six input rows, four accepted
and two excluded. Open the dashboard to explore the results or review the
excluded rows to see why each was removed.

## Development status

Stage F, Phase 27: release candidate 0.27.0. Stage A project management,
Stage B CSV/XLSX ingestion and profiling, and Stage C processing rules remain
available. The desktop now supports versioned pipelines, before/after previews,
background execution, persistent DuckDB results, run history, configurable
analytics and exports, flat JSON/Parquet/SQLite sources, dataset joins, an
interactive dependency graph and persistent local schedules.

## Requirements

- 64-bit Python 3.13
- Windows, VS Code, Python and Pylance extensions
- Git for version control
- Internet access for the first dependency installation

All runtime processing will work locally. See DataFlow_specs.pdf for the project scope.

## Set up and launch

**One-click setup:** Double-click `Setup-DataFlow.cmd` in this folder. It checks
the existing Python installation, installs 64-bit Python 3.13 for the current user via
WinGet if needed, prepares the virtual environment, verifies the dependencies, runs
tests, and opens DataFlow. Internet access is needed for missing packages. If a
setup error occurs, the window stays open so you can read the error.

After dependencies are installed, double-click `Run-DataFlow.cmd` to verify and
launch without installing or upgrading any packages.

### Manual setup

Open PowerShell in this folder. First check:

```powershell
python --version
```

If Python cannot start, check Windows Settings or install the 64-bit Python 3.13
runtime from https://www.python.org/downloads/windows/. Reopen PowerShell afterward.

Run the supplied setup script from this folder:

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\setup.ps1
```

The script creates or reuses .venv, installs requirements, checks the environment,
runs a headless Qt launch check, and runs tests and Ruff. It installs the pinned
versions in requirements-lock.txt. The execution policy option applies only to the child
PowerShell process. It does not change system policy. Inspect setup.ps1 before running.
If necessary, pass -PythonPath followed by the full path to Python 3.13.

After setup succeeds:

```powershell
.\.venv\Scripts\python.exe main.py
```

Expected result: DataFlow 0.27.0 with the sidebar, workspace, overview, contextual
breadcrumb and Phase 27 status bar. Click Projects to manage local workspaces.

## Manage projects

1. Click **Projects > New project**. Enter a name, optional description and parent
   folder (by default, `Documents\DataFlow`). Click **Create project**.
2. DataFlow creates a uniquely named workspace and opens it immediately. Its
   `project.sqlite` database stores the project metadata. The application keeps
   a separate `catalog.sqlite` under its Windows local application data folder
   (Qt's `AppLocalDataLocation`) to remember known workspaces and the active project.
3. Select a project to open it, edit its name or description, or close it. Editing
   its name does not change its physical workspace path. Closing leaves its files intact.
4. Archive a project to remove it from active use without deleting anything.
   Select the archived project and click **Restore**, then **Open** to use it again.
5. Restart DataFlow to verify that the project list and active project are saved.
   To register a workspace from another location, use **Open existing...** and
   select its `project.sqlite` file. If a workspace was moved, the same action
   reconnects its registered project to the new path.

Use the search field and status filter to locate projects. Multiple projects may
have the same display name and are assigned distinct folders and identifiers.
All project files remain on the local filesystem. SQLite is included with Python;
no separate database server or installation is required.

## Stage B: import and inspect data

1. Open or create a project, then choose **Import data**. Browse to
   `samples\sales.csv`. For CSV choose the encoding and delimiter. Header row 1
   is the default; choose another logical record or 0 (no header).
2. Click **Preview file**. The preview contains at most 100 data rows, raw values
   and sample type suggestions. CSV values are strings, so IDs such as `001`
   and zeros are preserved. Click **Save source** to record the file path, options,
   column names and SHA-256 fingerprint in the project's `sources` table.
3. Open **Data profile**, select the saved source, and click **Run full scan**.
   For sales, expect 6 rows, 4 columns, 1 exact duplicate after the first occurrence,
   0 missing cells, 5 distinct order IDs, and 2 product spelling-variant groups.
   A negative quantity remains a valid integer until a later business-rule check.
4. Select a column to inspect bounded examples of blanks, invalid types or variants.
   Choose an expected type (Text, Integer, Decimal, Date) or automatic inference.
   For Date, optionally specify the matching format. Click **Save type and rescan**
   to persist the setting and recompute the full report. Row numbers refer to data
   records after the header, not physical file lines.
5. For Excel choose `samples\attendance.xlsx`, click **Load sheets** if needed,
   select Attendance, preview and save. XLSX uses read-only openpyxl and Excel's
   cached formula results; it does not calculate formulas. Text IDs and simple
   zero-padding numeric formats are preserved. Legacy XLS is outside Stage B.
6. Reopen the app and choose the saved source. If the source moved, select the
   saved source in Import, browse to its new path, preview and save. If its contents
   changed, the full scan requests a new preview/save before using the new input.

Statistics are exact on the full scan. Missing means an empty or whitespace-only
field, not zero. Distinct counts exclude missing values. Duplicate counts compare
whole raw rows; case/space variants are advisory, not automatic spelling changes.
Type inference requires 80% agreement and protects leading-zero integer IDs.
Ambiguous dates need an explicit interpretation. Source files are never changed.
CSV empty physical lines and Excel trailing blank rows are ignored; explicitly
empty fields and interior Excel blank rows are counted. Header names must be unique
and nonblank. Exact counts use memory proportional to unique rows/values, and large
file limits are not yet benchmarked. Reads and full scans run in worker threads.

Existing Phase 3 projects are compatible: the additive `sources` table is created
only when saving the first source. No new packages are required for Stage B.

## Stage C: verify the processing engine

Double-click `Verify-StageC.cmd` to run the read-only sample pipelines and focused
engine tests. It uses the installed virtual environment and keeps the terminal
open so the result can be inspected. Alternatively, from PowerShell:

```powershell
.\.venv\Scripts\python.exe -m dataflow.engine.demo
.\.venv\Scripts\python.exe -m pytest -q tests/test_rules.py tests/test_pipeline.py
```

Expected sales result: 6 source rows, 4 accepted, 2 excluded (duplicate row 2
and negative quantity row 5), 10 units and INR 4,300.00. Revenue is calculated
in exact integer paise. Expected attendance result: 5 source rows, 3 accepted,
2 excluded (blank status and invalid date); text IDs `001` and `002` stay intact.
See `docs/stage_c_engine.md` for the rule settings, lineage and pipeline API.

The engine produces an in-memory result with one final outcome per input row,
original row values for review, step logs, and non-destructive outlier flags.
It validates all enabled rule settings and output schemas, orders dependencies,
rejects cycles, and can be cancelled between steps. Source fingerprint checks
prevent silent use of changed input files. Neither demo changes source files or
creates persistent run records. No additional package installation is needed.

## Stage D: desktop pipeline to analytics

1. Open a project and save `samples/sales.csv` using Import data.
2. Open **Pipelines**, select the saved sales source, enter a pipeline name, choose
   **Sales example** and click **Load example**. Edit, reorder, disable or add steps
   as needed. Click **Preview sample** for a before/after comparison (up to 100 rows).
3. Click **Save new version**, then **Run saved version**. Run history shows progress,
   logs, accepted data and review events. Expect 6 input, 4 accepted, 2 excluded.
4. Open **View dashboard**. Select Product as group, Revenue paise as measure and
   sum as operation; click **Update dashboard**. Expect 430,000 paise (INR 4,300).
5. Open **Reports & exports**, select the completed run and export accepted data
   or review events to CSV, XLSX or Parquet, or a quality report to HTML.
6. Reopen DataFlow to confirm the saved version and run remain available.

Run `Verify-StageD.cmd` for the focused integration tests, or `Run-DataFlow.cmd`
for all checks and the desktop application. See `docs/stage_d_workflow.md` for
storage, export safety and current limitations.

## Stage E: advanced features

1. **Import data:** save `samples/order_details.json` in the same project as
   `samples/sales.csv`. JSON must contain a flat array of objects. Parquet and
   standalone, checkpointed SQLite databases are also supported. For SQLite,
   click **Load sheets / tables**, select a table, preview and save.
2. **Dataset joins:** select sales on the left, order_details on the right,
   `Order ID` for both keys and `full` join. Click **Compute join**. Expect
   3 matched keys, 5 output rows and 5 issues. Save the joined source to use in
   Data profile or Pipelines; its audit JSON is in the project `joins` folder.
3. **Pipelines:** select a saved source, load the Sales example and click
   **Visual graph editor**. Drag nodes to rearrange them; drag the right port of
   one node onto another to connect. Disconnect using the From/To selectors.
   Cycles are rejected; schema errors prevent applying. Click **Apply graph**
   then **Save new version** to persist dependencies and node positions.
4. **Schedules:** select a saved version, set a local start time about one minute
   ahead and leave the repeat interval at Once (0). Click **Save schedule**.
   Keep DataFlow open; the scheduled execution will appear in Schedules and Run
   history. Repeat intervals are minutes; missed intervals coalesce on reopen.

Run `Verify-StageE.cmd` for focused tests (offscreen by default, `--desktop`
for the Windows Qt surface). Run `Verify-DataFlow-Native.cmd` for dependency
checks, an isolated launch check, all tests and Ruff using the laptop's Python;
the output is saved to `native-verification.log`. See `docs/stage_e_advanced.md`
for details and boundaries. No new dependency installation is required.

## Stage F: release, verification and academic documentation

- After a local build, open `dist\DataFlow\DataFlow.exe`. For distribution,
  extract `dist\DataFlow-Windows-x64.zip` and open `DataFlow\DataFlow.exe`.
  Copy the **entire** DataFlow folder, including `_internal`, to another Windows
  x64 PC; Python, VS Code and separate database servers are not needed there.
- To rebuild locally, double-click `Build-DataFlow.cmd` with the development
  environment already installed and the packaged app closed. The build extracts the ZIP to a temporary folder
  and verifies sales, attendance, exports, joins, scheduling and an isolated Qt launch. See
  `build-release.log` and `dist/release-check.json`. A passing build refreshes
  both the ZIP and the runnable folder.
  To override a deeply nested staging location, set `DATAFLOW_STAGING_ROOT`
  to a short writable folder or pass `-StagingRoot` to `build-release.ps1`.
- Run `Benchmark-DataFlow.cmd` to measure 600, 6,000 and 30,000 generated rows
  in temporary projects. Results are written to `benchmarks/results.json`.
- The exclusive execution lease prevents concurrent runs in a workspace.
  Interrupted attempts are marked failed at startup or the next run; prior
  completed snapshots are retained. Recovery does not silently retry work.
- [User guide](docs/user_guide.md) · [Architecture and data model](docs/architecture.md)
  · [Project report](docs/project_report.md) · [Presentation and viva](docs/demo_viva.md)
  · [Development and verification status](docs/development_status.md).

## Run checks

```powershell
.\.venv\Scripts\python.exe main.py --check-environment
.\.venv\Scripts\python.exe main.py --smoke-test
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
```

In VS Code, select .venv\Scripts\python.exe as the Python interpreter.

## Source layout

- main.py: entry point
- dataflow/app.py: application lifecycle and diagnostics
- dataflow/ui/: desktop windows
- dataflow/engine/: CSV/XLSX readers, profiling, processing rules and pipeline runner
- dataflow/storage/: SQLite metadata and pipeline versions, DuckDB run snapshots
- dataflow/reports/: CSV, XLSX, Parquet exports and HTML quality reports
- samples/: synthetic datasets
- tests/: automated tests

Do not modify the original datasets or commit real datasets, local databases,
the virtual environment or packaged builds.

