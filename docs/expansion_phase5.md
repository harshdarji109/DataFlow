# Phase 5 - Analytics, automation and reporting

Release 0.32.0 extends the existing desktop navigation, project metadata and
execution services.

## Analytics Studio

- Choose a completed legacy pipeline run or registered source, including
  managed workflow outputs and database snapshots.
- Configure an aggregation, group, numeric measure, multiple exact filters and
  an inclusive ISO date range. KPI cards show matching rows, aggregate and
  skipped nonnumeric rows.
- Display horizontal bars, columns, line charts or a ten-bin numeric
  distribution. The group table and matching-record drill-down are paginated.
- Save, reopen, update or delete a dashboard definition in the project.
  A completed-run dashboard can refresh to the newest successful run in the
  same pipeline when its configured columns are compatible.
- Export the selected dashboard to PDF or HTML with a chart and full grouped
  table, or CSV with its filter/aggregation settings and table.

The existing exact-decimal aggregation is reused for numeric values. Date
filters accept ISO dates or ISO timestamps. Distribution uses counts of
numeric values. Each saved dashboard contains a configurable chart and KPI
cards. Completed runs are immutable snapshots; a saved source dashboard uses
the currently registered source revision and verifies its fingerprint.

## Automation

In **Automation**, choose a saved pipeline/workflow version and a source slot,
then choose a file or nonrecursive folder and filename pattern. The input
format and read options are captured from the selected registered source.
The automation substitutes a managed copy for that source slot during the
triggered execution, while the registered template source remains usable in
other runs.

The scheduler requires a file to retain its observed size and modification
time for the configured stability delay. It hashes the file, copies it into
the project, checks source and copy fingerprints, and validates readability.
An event is keyed by version, source slot, input path and fingerprint,
preventing duplicate processing even for overlapping watch rules. Malformed
stable revisions are recorded as failures; a changed revision can be
processed after it stabilizes. The stability delay is user-configurable. Existing matching files are also
processed after their initial stability interval.

SQLite stores observations, per-revision processing state and attempt
history. Eligible transient failures retry with bounded exponential backoff.
The shared project execution lease prevents overlapping operations. A restart
reconciles interrupted claims with their linked durable run; an ambiguous
interrupted attempt requires review before another execution. A workflow with
published local or external results is excluded from automatic retry.

Select an optional HTML or PDF report for successful timed schedules and
file-triggered runs. Reports are saved under the project's
scheduled-reports folder. Publication and report failures are recorded
independently.

### Headless worker

Run one polling pass without an application window:

    DataFlow.exe --worker-once --project-db "C:\path\to\project.sqlite"

Omit --project-db to check registered projects using the normal user catalog.
Supply --catalog for a separate catalog. The optional --worker-report argument
writes the outcome to a new JSON file. A polling pass processes at most one
ready job; stability observations survive between invocations.

For execution while the window is closed, a user can optionally configure
Windows Task Scheduler to run the above command at a repeating interval while
Windows is running. The program uses the same execution lease and stored
schedule/trigger definitions. No system-level task registration is required
for the application itself.

## Reports

Quality reports can be saved as HTML or paginated A4 PDF with the same
structured data. Sections include run counts, operation logs, accepted data
quality, before/after quality scores, source identifiers, fingerprints and
available transformation history. Select an optional baseline completed run
for row-count, quality and input/output schema comparisons. A saved dashboard
linked to the selected run may be included with its filters and chart.

Exports use existing atomic writes and input/database path protection,
extended to pinned workflow sources and recorded automation inputs. The
headless PDF writer loads the Windows system font when Qt does not enumerate
it automatically. It does not redistribute system font files.

## Verification

The Phase 5 tests cover dashboard persistence and refresh, multiple filters
and date ranges, exact-decimal comparison against SQL Workspace, negative
values, empty datasets, histogram drill-down, PDF/HTML reports, stable files,
deduplication of overlapping triggers, retry, recovery, execution contention,
workflow output generation and the headless worker. Generated comparative
PDF pages and dashboard charts were rendered and visually reviewed.

Verification results for this release:

- Full regression suite: 182 passed.
- Native Windows startup, analytics, automation and legacy export tests: 51 passed.
- Ruff, environment diagnostic and source release acceptance: passed.
- Packaged release acceptance: 17 checks passed, including all earlier phases.
- Native packaged startup: exit code 0.
- Packaged headless worker: four independent invocations produced one timed
  run, one stable-file run, one PDF and one HTML report; subsequent polling
  found no duplicate file event. The scheduled PDF pages were rendered and
  checked for readability.
