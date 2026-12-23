# Stage E — Advanced workflow (Phases 19–22)

## 19: Additional sources

Supported: CSV, XLSX, UTF-8 flat JSON array of objects, scalar Parquet, and
SQLite `.sqlite`, `.sqlite3` or `.db` tables. JSON keys form the union of
columns in first-seen order, missing fields/null become blank text. JSON numeric
decimals retain their decimal text, and text IDs retain leading zeroes. Nested
JSON/Parquet values, binary cells, invalid headers, duplicate JSON keys and
unsupported formats are rejected. Parquet reads use DuckDB directly, without
requiring PyArrow at runtime. The existing bounded preview, fingerprint,
profiling and processing workflows apply to the new formats.

SQLite is a **standalone snapshot** reader: select an ordinary table in a closed
or checkpointed copy. Never use a live database with pending writes. DataFlow
refuses nonempty WAL or journal sidecars; opens the snapshot as read-only and
immutable, does not execute user SQL, and does not import views/virtual tables.

## 20: Dataset joins

- Select two saved sources and one corresponding key column per source in the
  UI. The engine also accepts lists of corresponding key columns.
- Inner, left, right and full join modes use exact raw key equality, no automatic
  case folding, whitespace normalization or numeric conversion. Blank keys do
  not match. Outer joins retain unmatched/blank rows on their selected sides.
- Duplicate keys on either side are treated as ambiguous; all involved rows are
  recorded in review and excluded from the output, rather than arbitrarily
  selecting a winner or multiplying financial records. This is a conservative
  one-to-one join policy, not SQL many-to-many semantics.
- The right columns are prefixed and names are collision-safe. Source row numbers
  are included for lineage. All issue records (side, row, key and reason) are
  saved to the accompanying audit JSON when publishing a uniquely named CSV
  inside the project `joins` folder. Both input fingerprints are rechecked.
- The resulting CSV is registered as a new reusable source. Joins are a separate
  preparation operation, not a node that reruns automatically inside a pipeline.
  To refresh a join after changes, recompute and publish a new joined source.

## 21: Visual pipeline builder

Open the graph from Pipelines; drag nodes to position them, drag the right port
to a target node or use accessible From/To selectors, add/edit/remove nodes,
disconnect edges, auto-arrange and fit the view. Cycles and missing dependencies
are rejected; rule schema preflight must pass before applying the graph. Save a
new version to persist rule dependencies and visual positions in SQLite.

Edges express **execution dependencies**. The existing engine performs stable
topological execution against a single working dataset. It does not produce
independent branch datasets or merge branch outputs. The list editor retains
saved graph dependencies; choose **Use list order** to explicitly replace them
with a sequential chain. Changing node positions alone does not change order.

## 22: Local scheduling

The Schedules page targets an immutable saved pipeline version. Enter local
start time and a repeat interval in minutes (0 for one-time). Enable/disable a
schedule without deleting its past history. The Qt event-loop timer checks all
available nonarchived registered projects while DataFlow is open. Scheduled runs
wait until other data operations finish, execute on a worker thread using the
same runner as manual runs, and publish to the normal DuckDB run history.

Definitions and occurrences are durable in project SQLite, with timestamps in
UTC, displayed in local time. A unique occurrence claim prevents firing the same
due time twice. An overdue repeating schedule coalesces missed intervals into
one run, preserving the interval cadence. One-time schedules disable after
claim. The application must be running; there is no Windows service or execution
while the laptop sleeps/shuts down. Scheduling uses the Qt timer rather than a
second independent scheduler thread/daemon; the existing APScheduler dependency
remains installed but is not required for this implementation.

## Boundaries and verification

The data engine and joins are in-memory; no measured large-data performance
guarantee. A crash during a scheduled occurrence can leave it marked running
(no automatic retries); earlier completed runs are retained. Run `Verify-StageE.cmd`
then `Run-DataFlow.cmd` on the laptop, including the sample join and schedule demo
in README. Final release/packaging work is outside this stage.
