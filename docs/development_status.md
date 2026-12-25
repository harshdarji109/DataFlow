# DataFlow development status

## Stage A

| Phase | Status | Next checkpoint |
| --- | --- | --- |
| 1 - Development environment and application foundation | Complete | User confirmed the application window launched successfully |
| 2 - Desktop UI foundation | Complete | User confirmed the new desktop overview launched successfully |
| 3 - SQLite and project management | Implemented; automated acceptance passed | Native Python 3.13 launcher/visible desktop check remains unverified |

### Phase 1 verification record

- All Python source and test files parsed successfully with the available Python 3.12 runtime.
- pyproject.toml and setup.ps1 passed syntax validation.
- The application help command ran successfully.
- Environment diagnostics correctly reported the missing dependencies and unsupported interpreter version.
- The desktop startup command reported missing PySide6 and returned a nonzero exit code.
- Windows has a registered Store Python 3.13 installation, but it could not be started from the current execution session.
- PyPI dependency lookup did not return PySide6. No complete local dependency set was available.
- User setup reached pytest, which reported 1 passed in 0.43 seconds. The preceding dependency and smoke checks passed.
- Ruff reported two import-format errors and one broad exception handler. Fixed all three and verified with the installed Ruff executable.
- The project virtual environment exists with Python 3.13.14 and required package metadata.
- On 22 December 2026, the user shared a screenshot of the successfully launched DataFlow 0.1.0 window. The generated requirements-lock.txt exists, confirming the verification script reached the dependency-lock step.
- The installed Ruff executable was run again and reported all checks passed.

### User test

Double-click Run-DataFlow.cmd. The launcher verifies the existing environment
without reinstalling the dependencies and opens the application after checks pass.
The visible window launch has been confirmed. No further Phase 1 changes are planned.

### Phase 2 verification record

- Built the 0.2.0 application shell with Overview, Projects, Import data,
  Data profile, Pipelines, Run history, Dashboard and Reports & exports.
- All navigation targets switch pages and synchronize selection and breadcrumb.
- Future feature pages are explicit placeholders. No databases, data import,
  pipeline processing or analytics are simulated or implemented in this phase.
- Added automated tests for startup, every sidebar link, overview shortcuts,
  returning from placeholder pages and invalid navigation.
- All 16 startup and navigation tests passed, and the separate headless launch
  check passed. The installed PySide6 and pytest-qt were exercised in the available Python
  3.12 runtime for offscreen UI tests. The Python 3.13 Store interpreter is
  still inaccessible from the execution session.
- Ruff checks passed. Rendered the interface at 1280x800 and 940x620 logical
  pixels; inspected the screenshots and checked the smaller workspace's scroll behavior.

### Phase 2 user test

Close the Phase 1 window, then double-click Run-DataFlow.cmd. This runs the
checks using the installed Python 3.13 environment and opens version 0.2.0.
Check the eight sidebar destinations, the overview shortcuts, the active page
highlight and breadcrumb. Resize the window and maximize it. The Projects page
must explain that project creation will be introduced in Phase 3.

- On 22 December 2026, the user shared a screenshot of DataFlow 0.2.0 running
  maximized on the laptop. The rendered overview, sidebar, breadcrumb and status bar
  were verified visually. Navigation and resizing were verified by the automated
  tests and offscreen layout checks. No user-reported UI issues remain.

### Phase 3 verification record

- DataFlow 0.3.0 implements project creation, selection, editing, closing,
  reopening, archiving and restoration. The Projects page also provides search,
  status filters and workspace details.
- Each workspace has its own `project.sqlite` database. A separate local catalog
  remembers registered workspaces and the active project. Existing databases are
  validated before registration; missing or moved workspaces are flagged and can
  be reconnected. Archiving preserves all workspace files.
- Added 13 automated storage and UI tests, covering persistence, project identity,
  invalid input, moved workspaces and the project lifecycle. All 29 tests passed
  in the available Python 3.12 runtime with installed PySide6 and pytest-qt.
- Reviewed offscreen project list and creation dialog screenshots. The smaller
  layout allows vertical scrolling and does not require horizontal scrolling.
- Ruff and the separate headless launch check passed. The agent session still
  cannot directly start the installed Store Python 3.13 interpreter; the user
  launcher runs the complete checks in that environment.
- Data ingestion, profiling, transformations and analytics remain deferred.

### Phase 3 user test

Close any old DataFlow window and double-click `Run-DataFlow.cmd`. Check version
0.3.0 in the status bar. Create a project named Sales Demo, edit it, close it,
open it again, and restart DataFlow to verify the active project is remembered.
Archive it, confirm its workspace is still present, restore it and open it again.
Create a second project and switch between them. Confirm the Overview and header
show the selected project. Report any errors before starting Phase 4.

### Phase 3 acceptance re-verification (22 December 2026)

- At the user's request, ran the entire project-management workflow through real
  Qt widgets and dialogs in two independent application processes using an isolated
  temporary catalog and synthetic projects. Created Sales Demo and Attendance Demo,
  switched projects, renamed and edited Sales Demo, closed and reopened it, and
  verified the header and Overview. The second process recovered both projects and
  the active selection, then successfully archived, restored and reopened the
  project. Search, status filters, and preservation of a sample CSV also passed.
- Added the reusable regression test `tests/test_phase3_acceptance.py`.
- Final result: 30 tests passed in 3.76 seconds, Ruff passed, and the separate
  headless application launch check passed.
- No real user projects or catalog entries were modified by these tests. The
  execution session could not start the Store Python 3.13 virtual environment
  (Windows reported the file could not be accessed), and desktop control failed
  to initialize. Tests used the available local Python 3.12.16 runtime and
  installed PySide6. Native Python 3.13 and visible desktop verification remain
  unconfirmed; automated acceptance does not imply those checks passed.

## Stage B — Data ingestion and profiling

| Phase | Status | Verification |
| --- | --- | --- |
| 4 - CSV ingestion engine | Implemented | Configurable encoding/delimiter/header, raw IDs, bounded preview, bad input tests |
| 5 - Excel ingestion | Implemented | XLSX sheet selection, header settings, dates, IDs, corrupt/missing workbook tests |
| 6 - Profiling engine | Implemented | Full row/column counts, missing/distinct/duplicate counts, type inference and variants, examples |
| 7 - Import and profiling UI | Implemented | Qt interaction tests, source settings/fingerprint persistence, reconnect, overrides, project isolation |

### Stage B verification record (23 December 2026)

- Recovered the previously approved Stage B phase definitions and matched the two
  project PDFs and four prompt templates. Each reader and the profiler were tested
  before integration; future pipeline execution and analytics were kept out of scope.
- Added `engine/readers.py`, `csv_reader.py`, `excel_reader.py`, `profiling.py`,
  `storage/sources.py`, `ui/import_page.py`, `ui/profile_page.py` and reusable data
  widgets. Added synthetic CSV and XLSX fixtures and focused automated tests.
- SQLite saves source path, format, read options, SHA-256 fingerprint, column names,
  and type overrides in an additive `sources` table within the existing project DB.
  No real user project data or source files were modified during testing.
- Tested the real Qt workflow: CSV preview, save, profile, date format override,
  reopen via a second MainWindow, file-change detection, moved-file reconnection,
  second-project isolation, Excel sheet selection and disabled controls without a project.
- 48 tests passed in 5.50 seconds; Ruff passed. The separate headless launch check
  passed. Rendered the Import and Data profile screens offscreen and checked narrow
  viewport width at 940x620; both page widths matched the viewport without page-level
  horizontal scrolling. The native Python 3.13 Store interpreter still cannot be started
  from the execution session. Tests used Python 3.12.16 and available installed packages.
- Inference and exact counts use standard-library parsing and counters to preserve
  raw values rather than automatically coercing IDs through a dataframe. No large-file
  memory/time guarantee has been measured. Excel uses cached formula values.

### Stage B user test

Close the previous window and double-click `Run-DataFlow.cmd` (no reinstall).
Create/open a test project. Preview `samples/sales.csv` and verify 6 rows, 4 columns.
Save the source, open Data profile and run a full scan; verify one duplicate, no
missing cells and two spelling variant groups in Product. Select Product to inspect
the examples. Import `samples/attendance.xlsx`, pick the Attendance worksheet and
verify the IDs retain leading zeros, one missing status and an invalid date. Save a
type override and restart the app to confirm project and source settings persist.
On 23 December 2026, the user shared a screenshot of DataFlow running on their
Windows desktop with the Sales project open. The full scan reported 6 rows,
4 columns, 1 duplicate, 0 missing cells, 5 distinct order IDs and 2 Product
variant groups, matching the synthetic sales fixture. Native launch and the CSV
profiling workflow are visually confirmed. The XLSX workflow, saved overrides
and reopen behavior passed automated tests but were not separately demonstrated
in the screenshot. Do not start Stage C until the user explicitly approves it.

## Stage C — Core data processing engine

User approved all six phases on 23 December 2026.

| Phase | Status | Verification |
| --- | --- | --- |
| 8 - Duplicate detection | Implemented | Exact matches, keep first, key conflicts, original row review |
| 9 - Missing value handling | Implemented | Keep/replace/exclude, zero and text IDs preserved |
| 10 - Data validation | Implemented | Types, required fields, numeric ranges, dates, regex and allowed values |
| 11 - Data transformation | Implemented | Text mapping, rename, filter, explicit cast, decimal arithmetic and integer paise |
| 12 - Statistical outliers | Implemented | IQR and population Z-score, advisory flags without deleting rows |
| 13 - Pipeline execution engine | Implemented | Stable DAG ordering, schema preflight, disabled steps, step counts, row outcomes, cancel and replay |

### Stage C verification record (23 December 2026)

- Followed the approved phase plan. Added independent rules in `engine/rules/`,
  shared immutable dataset and review contracts, and the dependency-aware runner
  `engine/pipeline.py`. Kept the desktop builder, persistent versions, run storage,
  DuckDB output, dashboards and exports outside Stage C.
- Tested all 23 independent rule checks before integration. Added 16 pipeline
  integration checks; 39 Stage C checks passed. The full application suite ran
  with 87 passing tests in 6.77 seconds. Ruff and the headless Qt launch check passed.
- Read-only sample demo passed: sales 6 in, 4 accepted, 2 excluded (rows 2 and 5),
  10 units, INR 4,300.00 exact using integer paise. Product totals: Mouse 2,500,
  Keyboard 1,200, USB Cable 600. Attendance: 5 in, 3 accepted, 2 excluded,
  with leading-zero IDs preserved. Automated attendance tests exercised CSV and XLSX.
- Tested JSON replay, circular/missing dependencies, schema checking, disabled rules,
  one terminal outcome per input row, source file changes, and cooperative cancellation.
  Earlier results are immutable in memory; persistent run recovery is future work.
- Added `Verify-StageC.cmd` and `docs/stage_c_engine.md`. Bumped app version to
  0.13.0; desktop pipeline editor remains an explicit placeholder. No real user
  project, input file or stored result was changed during implementation and testing.
- Python 3.13 Store virtual environment still cannot start from the execution session;
  checks used the available local Python 3.12.16 runtime and installed libraries.
  Native launcher verification requires running `Verify-StageC.cmd` on the laptop.

### Stage C user test

Double-click `Verify-StageC.cmd`. Confirm both sample summaries and 39 focused
tests pass; the terminal stays open. Double-click `Run-DataFlow.cmd` to verify the
full suite and launch the unchanged Stage B UI with Phase 13 status. The pipeline
editor and run buttons will arrive in the next approved stage. Do not begin Stage D
until the user explicitly approves it.

## Stage D - Integrated analytics and reporting

User approved phases 14–18 on 23 December 2026.

| Phase | Status | Implemented workflow |
| --- | --- | --- |
| 14 - Pipeline builder | Implemented | No-code rule configuration, add/edit/reorder/enable/disable, sample comparison, immutable versions |
| 15 - Analytical storage | Implemented | Per-project DuckDB run snapshots, accepted data, review events, outcomes, logs and quality statistics |
| 16 - Execution and monitoring | Implemented | Background execution, step progress, cooperative cancellation, persisted history and review reason filtering |
| 17 - Dashboard | Implemented | Configurable group, measure, aggregation and filter; KPI summary, interactive bar chart and results table |
| 18 - Reports and exports | Implemented | CSV, XLSX and Parquet accepted/review data, HTML quality report, safe publication of output files |

### Stage D verification record

- Final full regression: 93 tests passed in 17.33 seconds (six Stage D tests
  covering the integrated workflow); Ruff and the headless Qt launch check passed.
- Automated tests cover two immutable pipeline versions and persistent run
  snapshots, cancellation and failure isolation, exact numeric group totals,
  export round trips and overwrite protection, parameter forms and the desktop
  workflow from preview to run, review, dashboard, export and reopen.
- Synthetic Sales example: 6 input rows, 4 accepted, 2 excluded; group totals
  Mouse 250,000 paise, Keyboard 120,000 paise, USB Cable 60,000 paise; total
  430,000 paise (INR 4,300.00). All checks use isolated temporary workspaces.
- Rendered the four new desktop pages offscreen at 1440x960 and checked a
  940x620 viewport with no page-level horizontal overflow. Individual data
  tables can scroll horizontally. No real user project or input was changed.
- Python 3.13 Store runtime is inaccessible from the execution session; offscreen
  verification used Python 3.12.16 and available installed libraries. Parquet
  write/read verification uses DuckDB itself. Native laptop test is pending.
- App version 0.18.0. See `docs/stage_d_workflow.md` and `Verify-StageD.cmd`.

### Stage D user test

Close the old app, run `Verify-StageD.cmd`, and then `Run-DataFlow.cmd`.
Follow the Sales example in README. Confirm sample preview, saved version,
run results, review filters, dashboard totals and exported files; restart to
confirm persistence. Do not start Stage E before user approval.

## Stage E - Advanced workflow tools

User approved phases 19–22 on 23 December 2026.

| Phase | Status | Implemented workflow |
| --- | --- | --- |
| 19 - Additional data sources | Implemented | Flat JSON, scalar Parquet, read-only SQLite ordinary tables; shared preview/profile/load and fingerprint checks |
| 20 - Dataset joins | Implemented | Inner/left/right/full exact-key joins, unmatched/missing/ambiguous-key review, saved derived source and audit manifest |
| 21 - Visual pipeline builder | Implemented | Draggable nodes, drag-to-connect ports, remove edges, add/edit/remove rules, graph/schema validation, saved graph positions |
| 22 - Pipeline scheduling | Implemented | One-time/interval schedules on saved versions, automatic background runs, persistent occurrence history and run IDs |

### Stage E verification record (23 December 2026)

- Final full regression: **105 tests passed in 22.97 seconds**, including ten
  focused Stage E tests and two added navigation checks. Ruff and application
  headless startup passed.
- Verified flat JSON exact decimal/leading-zero text, invalid/nested/duplicate
  JSON rejection, actual Parquet import/profile, quoted SQLite table names,
  read-only source fingerprints, journal rejection and the actual SQLite table
  picker. Older SQLite metadata reopened, saved source overrides and migrated
  pipeline versions to store layout positions without changing prior versions.
- Verified four join modes and explicit conflict review. Sample Sales CSV plus
  order_details.json full join: 3 matched keys, 5 output rows, 5 issue records;
  derived source was saved/reopened and original files remained unchanged.
- Verified actual node dragging and port connection, cycle rejection, stored
  graph layout and execution of the saved graph (4 accepted sales rows).
- Verified one-shot and repeating schedules, missed-interval coalescing, failed
  scheduled run recording, no duplicate execution of the same due time, and
  automatic execution while another project was active. Run IDs link schedule
  occurrences to the usual DuckDB run history.
- Rendered new pages offscreen; checked 940x620 viewport without page-level
  horizontal overflow. Inspected the graph and confirmed all six nodes visible
  at 100% scale after initial fit correction.
- App version 0.22.0; native Python 3.13 Store interpreter still inaccessible from
  the execution session. Automated verification used the available Python
  3.12.16 runtime and Qt offscreen. Native verification remains pending; no real
  project or source was modified. No additional dependency installation required.
- Design boundaries: conservative one-to-one joins exclude ambiguous duplicate
  keys; joined output is saved as an independent reusable source. Visual edges
  express dependencies on a single shared dataset, not independent data branches.
  Scheduler uses the Qt event loop, runs only with DataFlow open, and has no
  automatic interrupted-run retry. Large-data benchmarking is not yet complete.

### Stage E user test

Close the old app and run `Verify-StageE.cmd`, then `Run-DataFlow.cmd`. Follow
the sample join, graph and scheduling walkthrough in README and verify the run
history after a scheduled execution. See `docs/stage_e_advanced.md` for details.
Do not begin the next stage without the user's approval.

### Native laptop verification follow-up (23 December 2026)

- Launched the verification scripts through Windows File Explorer using the
  installed `.venv` Python 3.13.14 (64-bit), bypassing neither security settings
  nor the user's environment. `pip check`, all dependency imports, isolated Qt
  startup, full regression and Ruff passed. The full suite reported 105 passed
  in 24.26s, then passed again in 23.15s after the graph-test adjustment;
  `native-verification.log` records the final output.
- Two Windows-platform Stage E runs reported 10 passed (9.01s and 8.93s).
  Windows emitted a non-terminating `0x8001010d` diagnostic in pytest-qt's event
  loop on both runs; the tests still finished successfully. Offscreen full-suite
  verification did not emit this diagnostic. `Verify-StageE.cmd` now defaults to
  offscreen and accepts `--desktop` to exercise the Windows Qt surface.
- `Verify-DataFlow-Native.cmd` runs the entire verification without opening or
  modifying real projects. All integration data remained in isolated temporary
  workspaces, including the scheduled executions. No additional installation.

## Stage F — final testing and release (Phases 23–27)

Approved by the user on 23 December 2026. Release candidate: 0.27.0.

### Phase 23 — comprehensive testing and recovery
- Acquires an exclusive per-project in-process/OS execution lease for manual and
  scheduled runs. A terminated process releases the OS lock. Startup and later
  execution reconcile stale running attempts and linked schedule occurrences.
  Interrupted attempts fail without an automatic retry; previous successful
  snapshots remain available.
- Added integration tests including an actual abrupt subprocess exit, lease
  exclusion, scheduler reconciliation, invalid input formats, and a full
  isolated release acceptance workflow. The tests use temporary workspaces.
- Native laptop Python 3.13.14 x64: dependency diagnostics, pip check, Qt
  offscreen launch, 114 tests in 28.64 seconds, and Ruff all passed. Qt emitted
  a nonfatal font-directory notice during the offscreen smoke test. See
  native-verification.log and stage-f-verification.log for exact output.

### Phase 24 — performance
DuckDB publication now batches bound inserts rather than inserting one row at
a time. Synthetic sales benchmark on this Windows laptop, using Python 3.13.14:

| Input rows | Accepted | Excluded | Read (s) | Rule engine (s) | End-to-end (s) |
|---:|---:|---:|---:|---:|---:|
| 600 | 400 | 200 | 0.0237 | 0.0125 | 0.4805 |
| 6,000 | 4,000 | 2,000 | 0.0343 | 0.1282 | 1.4762 |
| 30,000 | 20,000 | 10,000 | 0.0794 | 0.4556 | 6.2732 |

All row counts and monetary totals verified, both in memory and in persisted
results. End-to-end includes independent input load, rule execution, audit and
snapshot publication; timings are one observed run per size, not a guarantee.
No peak RAM measurement or larger workload claim. Reproduce via
Benchmark-DataFlow.cmd; raw figures are in benchmarks/results.json.

### Phase 25 — desktop polish
Externalized theme to bundled styles.qss, refined focus/selection/disabled
states, added accessible control names, progress/status feedback, and safer
error handling and table rendering. The offscreen Qt startup and automated UI
tests passed. This is an accessibility improvement, not a certified accessibility
audit.

### Phase 26 — packaged release
DataFlow.spec and Build-DataFlow.cmd build a windowed PyInstaller onedir
distribution under dist/DataFlow. Native packaged acceptance passed:
sales, XLSX attendance, CSV/XLSX/Parquet/HTML exports, JSON join, scheduled
execution, and isolated UI launch. A second test ran from the packaged
directory with system-only PATH and empty PYTHONPATH/PYTHONHOME, also passed.
See dist/release-check.json and dist/standalone-check.json. The whole folder
must be copied; no separate Python or developer tools should be required.
The unsigned distribution was tested on this laptop only; verification on a
different clean Windows x64 PC remains pending.

### Phase 27 — documentation and academic preparation
README, user guide, architecture (component, sequence, ER diagrams), project
report draft, and presentation/viva outline added or updated. The academic
report still needs the actual student/mentor/institution details and the
college-specific submission template. The presentation outline is not a PPTX.

All Stage F implementation tasks completed. External-PC compatibility sign-off
and institutional formatting are the remaining user/team tasks.

## Feature expansion — Phase 0 foundation

Completed 25 December 2026 on release 0.27.0, revision `addee85`. The baseline
passed 128 tests, and four new reusable fixture and compatibility tests bring
the full suite to 132 passing tests. Ruff, dependency checks, native Windows
startup and the packaged release acceptance check passed.

The foundation includes synthetic Excel and CSV datasets, a frozen v0.27.0
workspace with historical results, and documented contracts for source
revisions, derived datasets and row provenance. See
[Phase 0 foundation](expansion_phase0.md) for the verification details and
compatibility design. The next implementation milestone is Phase 1, bulk
import followed by SQL Workspace.

## Feature expansion — Phase 1

Implemented in release 0.28.0. Bulk import appends selected CSV/XLSX sources
with explicit column mapping, verified source fingerprints and persisted row
origins. SQL Workspace runs bounded read-only queries on approved project data,
with saved queries, execution history, result paging and CSV/XLSX/Parquet export.

The full automated suite passed (147 tests), including 14 Phase 1 feature
tests. Ruff, the dependency check and native Windows desktop startup passed.
The rebuilt Windows executable and ZIP passed all eight packaged checks.

See [Phase 1](expansion_phase1.md) for the new functionality, storage model and
verification details. The packaged release check now includes both features.

## Feature expansion — Phase 2

Release 0.29.0 adds SchemaGuard, metadata-only schema revision history, pipeline
and schedule impact analysis, and validated candidate mappings. Data profile
now offers configurable quality scores and opt-in rule suggestions. New
missing-value replacement and cross-column validation rules are editable in
the existing pipeline editor. Completed runs store before/after quality scores.

The full suite passed 153 tests. See [Phase 2](expansion_phase2.md) for behavior,
implementation and verification details. The Windows build passed all ten
packaged acceptance checks.

## Feature expansion — Phase 3

Release 0.30.0 implements DataTime managed revisions, historical comparison,
source and completed-run restoration, and reference-aware retention review.
Data Lineage records field transformations with completed results, traces
bulk and chained join inputs, and displays recorded export events.

The full regression suite passed 160 tests, including the Phase 3 integration
and desktop checks. Ruff, dependency compatibility and native Windows startup
passed. See [Phase 3](expansion_phase3.md) for implementation details. The
rebuilt executable passed all twelve release acceptance checks.

## Feature expansion — Phase 4

Release 0.31.0 introduces Pipeline Studio with multi-source workflow versions,
independent branches, join/append nodes, managed outputs, node previews and
workflow scheduling. Data Connect adds PostgreSQL, SQLite and DuckDB connection
profiles, read-only extraction, schema impact analysis, and transactional
destination publication. See [Phase 4](expansion_phase4.md) for implementation
and limitations.

## Feature expansion - Phase 5

Release 0.32.0 adds Analytics Studio saved dashboards with multiple filters,
date ranges, KPI cards, chart types and drill-down. Automation supports
stable-file and folder triggers with persisted claims, retry history and a
headless worker. Reports support PDF and comparisons between completed
runs, including optional saved analytics and scheduled report generation.
See [Phase 5](expansion_phase5.md) for behavior and setup.
