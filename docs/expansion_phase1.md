# DataFlow expansion — Phase 1

Release 0.28.0 implements bulk file import and the SQL Workspace.

## Bulk file import

Open **Import data > Bulk import**. Select CSV or XLSX files, or the CSV/XLSX
files in one folder. Configure each worksheet and header row, inspect the
files, align target column names, preview the combined records, and publish
a named source. The output can be profiled and processed by existing pipelines.

The importer verifies file fingerprints, reads raw text through the existing
reader contract and assigns unique combined row numbers. Missing fields are
blank, and input order is deterministic. `import_batches` holds the combined
source fingerprint and a manifest of the inputs, column mappings, input revision
identifiers and contiguous output row ranges. The **Batch origins** button
displays those ranges. Original input rows can be identified by the saved input
revision and one-based data record number.

Bulk publication stages a CSV in the project's `imports` directory, rechecks
the inputs, and registers the source and manifest in one SQLite transaction.
An identical retry returns the same saved source. A failed or cancelled
publication rolls back its metadata and removes newly published temporary
output. The project execution lease coordinates workspace writes. Original
bulk input paths are also protected during exports.

## SQL Workspace

Open **Analyze > SQL Workspace**. Check the sources and completed runs that
should be available, inspect their columns, and run a single SELECT or WITH
query. The editor provides syntax highlighting, a starter SELECT, history and
named queries. Results are paginated, and the retained result may be exported
as CSV, XLSX or Parquet.

The SQL engine copies approved data into a private in-memory DuckDB connection.
Raw sources use VARCHAR to retain exact text identifiers; completed runs retain
their stored types. Use explicit SQL casts for numeric analysis of raw sources.
The query connection disables external access and extension loading, and
locks that configuration. The project databases are never attached to it.

The workspace has a two-million-cell input limit, a 10,000-row and 200,000-cell
result limit, and a 30-second deadline. DuckDB is configured with a 256 MB
memory limit, two threads and no temporary spill files. The worker supports
cancel checks and DuckDB interruption. Actual memory usage and interruption
latency depend on the query and system resources.

SQLite `sql_queries` contains saved query definitions and execution history.
The UI shows all named queries and the most recent 100 execution attempts.
Queries and selected source/run identifiers persist when the project reopens.

## Verification and compatibility

- All 147 automated tests passed, including 14 Phase 1 feature tests.
  Ruff, Python dependency compatibility and native Windows startup passed.
  Both feature screens were inspected using the native Qt Windows backend.
- The three Phase 0 Excel fixtures combine into 300 data rows, retaining
  leading-zero IDs, preserving input bytes, mapping columns and identifying
  the original row for every combined data row.
- Bulk tests cover changed inputs, malformed/missing inputs, duplicate batch
  retry, cancellation at publication and registration rollback.
- SQL tests cover exact sales revenue (430,000 paise), joining approved data,
  query history, pagination, capped results, cancellation, timeouts, export
  formats, prohibited statement types, blocked external reads, and input
  overwrite protection.
- Existing v0.27.0 fixtures, source readers, rules, pipeline execution, joins,
  scheduling and run snapshots remain covered by the regression suite.
- The packaged release acceptance contract includes bulk import and SQL in
  addition to the existing six checks. All eight passed in the rebuilt Windows
  package. See `dist/release-check.json` for the packaged application results.

The next planned milestone is SchemaGuard and the Data Quality assistant.
