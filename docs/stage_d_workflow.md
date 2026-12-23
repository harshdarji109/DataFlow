# Stage D — Integrated desktop workflow (Phases 14–18)

## Data lifecycle

1. Import a source and save its fingerprint and read settings in `project.sqlite`.
2. Configure the ordered rule list; preview a sample without saving a run.
3. Save an immutable version in SQLite. Changing rules requires a new version.
4. Execute against the fingerprint-verified source. Progress is emitted per step;
   cancellation is cooperative. The original source is never edited.
5. Publish the completed snapshot atomically in `analytics.duckdb` inside the
   project workspace. The snapshot contains clean data, source/version references,
   review events, step logs, row outcomes and per-column quality statistics.
   Failed/cancelled attempts are recorded without replacing previous successes.
6. Choose a historical completed run for analytics or export, even after restarting.
   Filter the review table by reason code to inspect specific issues.

## Dashboard and reporting

- Group by any output column, apply an exact-value filter, and calculate count,
  sum, average, minimum or maximum. Numeric aggregations report skipped values.
- The top ten groups appear in a horizontal bar chart with hover details; the
  table includes all groups. Aggregation uses Decimal after loading the snapshot;
  paise values remain exact and the INR display is rounded to two decimals.
- Export all accepted rows or review events to CSV, XLSX or Parquet. HTML quality
  reports include run counts, step logs, review reasons and column quality.
- Export files are staged before publishing; existing targets require confirmation
  and registered input files and project databases are protected. CSV preserves raw
  text; for spreadsheet use prefer XLSX, which writes text cells without formulas.

## Current boundaries

- The editor is an ordered no-code list with schema preflight, not a drag-and-drop
  graph editor. Each pipeline uses a single saved input source. No scheduling or
  multi-source joins are implemented in this stage.
- The engine and dashboard load data in memory. Large-dataset memory/time limits
  have not been benchmarked. UI previews cap displayed data at 100 rows/events.
- Cancellation takes effect at cooperative checks, not necessarily mid-operation.
  A process killed unexpectedly may leave an unfinished run marked running; earlier
  completed runs remain intact. Automatic recovery is not yet implemented.
- Native Windows Python 3.13 verification must be completed by launching the
  supplied verification and run scripts on the laptop. Automated tests in the
  execution session used the available Python 3.12.16 runtime and Qt offscreen.
