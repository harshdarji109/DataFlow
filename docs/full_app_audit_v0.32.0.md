# DataFlow comprehensive application audit

**Version** 0.32.0

**Scope** Phases 0-5, desktop controls, pipeline and workflow processing,
storage, reporting, database connectivity and the existing Windows executable.

## Executive result

The application passed the audited user journeys. The final native Windows
regression suite passed 238 tests, with the real PostgreSQL test deliberately
skipped in the ordinary run because it requires an isolated server. That
test passed separately against an authenticated PostgreSQL 17.12 server.
This accounts for 239 passing test cases, including 57 new audit cases.

Click instrumentation recorded every one of the 157 distinct button actions
in the inspected inventory, including the 131 statically named custom
controls, navigation, generated actions and the rule/graph dialog buttons.
Python call instrumentation observed all 645 declared top-level functions
and class methods. The latter measures function entry; individual branch
and input assertions are recorded by the test cases.

The existing packaged executable passed 17 fresh release acceptance checks
and a native Windows launch. All 79 packaged DataFlow modules have matching
compiled code with the local project source. No production-code defect was
identified in the exercised scenarios. The audit introduces additional
regression tests and this report.

## Desktop page results

| Page | Verified operations | Result |
|---|---|---|
| Overview | Sample project, latest run, asset shortcuts, run review, accepted/excluded filters, pages and close | Pass |
| Projects | Create, browse parent folder, cancel, edit, reopen existing, archive, restore, close, validation and error handling | Pass |
| Import data | Browse, preview, options, save sources, profile navigation, bulk file/folder selection, remove, inspect, preview mapping, publish, cancel, batch origins | Pass |
| Data profile | Full scan, field type changes, quality score and suggestions, draft creation and cancellation | Pass |
| Dataset joins | Inner, left, right and full joins, duplicate-key handling, preview, saved result and source origins | Pass |
| SchemaGuard | Compare candidate, detect removed/renamed columns and dependencies, save candidate and mapped pipeline version | Pass |
| DataTime | Capture, automatic history, compare, pagination, restore, export and explicit retention | Pass |
| Data Lineage | Find by field value, trace source row, field changes, review records and audit export | Pass |
| Pipelines | New, edit, add, remove, toggle, move, save/open version, preview, run, examples, graph editor, connections, drag, arrange and fit | Pass |
| Pipeline Studio | Add all six node types, configure/edit/remove, dependency protection, graph selection and movement, preview, cancel, save, execute, conversion and history | Pass |
| Data Connect | SQLite, DuckDB and live PostgreSQL profiles, test, browse tables and columns, extract, refresh, schema impact, publication, append and rollback | Pass |
| Run history | Run selected version, cancellation, persisted results, workflow details, dashboard and export navigation | Pass |
| Automation | Timed schedules, enable/disable, file/folder triggers, stability, duplicate prevention, retry, recovery, contention, reports and headless worker | Pass |
| Analytics Studio | Run/source dashboards, save/open/delete, latest-run refresh, exact filters, date ranges, aggregation, all four chart types and tooltips, group/result pagination, drill-down, export | Pass |
| SQL Workspace | Dataset selection, SELECT insertion, execute, cancel, Save/Load, pagination, export and unsafe SQL rejection | Pass |
| Reports & exports | CSV, Excel, Parquet, HTML and PDF, comparative reports, dashboard inclusion, atomic output protection | Pass |

All 16 pages were opened at 940x620 and 1280x800. The audit made 236
visible-control reachability checks across the pages and scrollable sidebar;
all were reachable. Screenshots were captured at both sizes.

## Pipeline processing

- Every rule family and all 15 processing forms were accepted through their
  real dialog OK button and executed against independent expected results.
  The form suite exercised 42 parameter configurations and a cancellation
  case, including duplicate, missing-value policies, validations, text
  operations, rename, all nine filter operators, arithmetic, conversions,
  IQR and Z-score.
- The built-in Sales example produced 6 input, 4 accepted, 2 excluded, and
  INR 4,300 in revenue. The Attendance example produced 5 input, 3
  accepted and 2 excluded.
- UI-created multi-source workflows checked cleaning, append, join, managed
  output, database destination and conversion from a saved pipeline. The
  larger workflow appended 261 rows, matched 31 join records and committed
  the matching records to a database.
- Invalid graph dependencies, failed runs, cancellation, changed source
  files, publication rollback and process-restart recovery were tested.

### Larger realistic input

A deliberately imperfect 100-record, 15-column sales dataset was imported
through the app as CSV, XLSX, JSON, Parquet and SQLite. Every import retained
100 rows and 15 columns, including a leading-zero identifier.

The eleven-step cleanup pipeline reconciled as follows.

| Metric | Expected | Actual |
|---|---:|---:|
| Input | 100 | 100 |
| Accepted | 95 | 95 |
| Excluded | 5 | 5 |
| Flagged | 3 | 3 |
| Output columns | 16 | 16 |
| Calculated revenue (paise) | 1,601,250 | 1,601,250 |

SQL Workspace independently returned the same accepted count and total.
CSV, Excel and Parquet exports were reopened and verified. The PDF report
was rendered page by page and inspected for legibility. Fingerprints
confirmed that all five original input files remained unchanged.

## Real PostgreSQL test

A portable Windows PostgreSQL 17.12 binary archive was obtained from the
official EDB distribution, and its published SHA-256 checksum was verified.
A fresh password-authenticated cluster listened on a randomly selected
localhost port for the test only.

Application operations exercised actual authentication, schema/table
browsing, typed column metadata, read-only extraction, leading-zero IDs,
numeric precision, snapshot refresh after a schema change, new-table
publication, explicit append, constraint rollback and a workflow
destination. The desktop Data Connect buttons also connected and published
through the actual server. The server denied a deliberate write in a
read-only transaction and rolled back a deliberately conflicting append.

The server was stopped cleanly and temporary binaries/clusters were removed.
The server log and verified checksum remain in the local QA evidence folder.

Official distribution: [EDB PostgreSQL binaries](https://www.enterprisedb.com/download-postgresql-binaries).

Archive integrity: [EDB SHA-256 for the tested 17.12 Windows archive](https://get.enterprisedb.com/postgresql/postgresql-17.12-4-windows-x64-binaries.zip.sha256).

## Executable and automation

- Existing DataFlow.exe 0.32.0 passed a fresh 17-check release acceptance
  run in an isolated environment with the development Python path removed.
- Native packaged smoke startup returned exit code 0.
- Four independent headless process invocations produced exactly one
  scheduled run and one file-triggered run. The intervening and final
  passes were idle. The runs generated one PDF and one HTML report.
- All 79 DataFlow modules embedded in the executable matched the compiled
  local source modules.

## Audit boundaries and remaining optional setup

The work used isolated projects and test data, including an isolated local
database. The test suite covers the specified rule configurations,
representative edge cases and failure paths; every possible input and
concurrent system condition cannot be inferred from function-entry coverage.
Windows Task Scheduler installation is optional user configuration. The
headless worker itself was tested as a standalone executable without
opening the application window.

Current reproducible test status: 238 passed and one environment-dependent
skip in the final ordinary suite, plus the independently passing live
PostgreSQL test. Ruff, the dependency diagnostic and Git whitespace checks
passed.

## Local evidence and repeatable checks

- [Button-by-button inventory](../build/qa/full-app-audit/button-inventory.csv)
- [Function-by-function inventory](../build/qa/full-app-audit/function-inventory.csv)
- [Full native suite log](../build/qa/full-app-audit/combined.log)
- [Fresh packaged acceptance JSON](../build/qa/full-app-audit/packaged-release-check.json)
- [Page screenshot overview](../build/qa/full-app-audit/page-overview.png)
- [Layout reachability results](../build/qa/full-app-audit/layout-audit.json)
- [Real PostgreSQL server log](../build/qa/full-app-audit/postgres/server.log)

New tests are in test_app_buttons_audit.py, test_rule_forms_audit.py,
test_dataflow_stress_audit.py and test_postgresql_live_audit.py under tests.
The live PostgreSQL test is opt-in for a disposable authenticated server.

The audit is local. Production source and the existing 0.32.0 executable
required no modifications. No commit or push was performed.
