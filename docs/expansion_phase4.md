# Phase 4 — Multi-source workflows and live database connectivity

Version 0.31.0.

## Pipeline Studio

- Create independent source nodes and connect them through cleaning, validation,
  filtering, join and append nodes. Add any number of terminal managed outputs.
- Source revisions can be pinned or follow the latest registered source. Rule
  configuration reuses the existing no-code rule editor.
- The canvas displays dependencies and supports movable nodes. Configure ordered
  input connections through Edit / connect. Save the graph as an immutable version.
- Preview intermediate node data, inspect row counts, join issues and rule events,
  and cancel processing before publication.
- Convert a saved pipeline to a separate workflow draft. Existing pipeline
  versions continue to work through the original runner.
- Run history includes workflow runs and output details. Schedules can execute
  either saved pipeline or workflow versions while DataFlow is open.

The graph is validated before extraction. Joins retain the existing conservative
duplicate-key semantics. Append requires matching ordered columns. Each output is
registered as a project-managed CSV source with row-origin links, making it
available in Data profile, SQL Workspace, and subsequent pipelines. Local outputs
are published together. Per-node logs and workflow versions are stored in the
project SQLite metadata database.

## Data Connect

- Save connection profiles for PostgreSQL, SQLite and DuckDB. Database passwords
  are entered for the current operation/session and are excluded from metadata.
- Test connectivity, list accessible tables and views, inspect column names and
  types, and extract a read-only snapshot.
- Extracted snapshots are captured in DataTime. Refresh a previously extracted source to retain its source identity and compare
  the live schema with the previous extraction. SchemaGuard identifies affected
  legacy pipelines and workflow versions and performs candidate-schema preflight.
- Publish a registered source or use a workflow destination node to create a new
  table or append to an existing table. Saved destinations verify their connection
  profile before execution. Appends require matching column names;
  database constraints still apply. New tables use text columns.
- Database publications use independent transactions and have separate audit
  status. A failed destination retains the already committed local outputs. An
  interrupted publication is marked unknown and requires inspection before retry.

PostgreSQL uses the psycopg binary connector. SQLite and DuckDB are included
with the application. PostgreSQL scheduled destinations must have an available
passwordless authentication arrangement. Manual runs prompt for a password.
Database snapshots are CSV and therefore represent SQL NULL as an empty field.
This phase supports new tables and append. Multi-key joins are supported by the
engine; the workflow editor currently configures a single key pair per join.

## Validation

The automated acceptance checks cover branching, joins, append, source
revision failures, cancellation, workflow scheduling, row origins, database
snapshots, schema refresh, new-table publication and transaction rollback.
SQLite and DuckDB are exercised against isolated local databases. PostgreSQL
driver loading is verified; live PostgreSQL server access requires a configured
server and credentials.

Verification record

- Full regression run after the Phase 4 UI additions: 170 passed, one Phase 3
  restart test timed out while the Windows release was building. The restart
  test passed when rerun by itself.
- Targeted Phase 4 and DataTime tests: 11 passed, including automatic capture
  of extracted database revisions.
- Native Windows startup and Phase 4 desktop tests: 38 passed.
- Ruff and the Python dependency environment check passed.
- A PostgreSQL connection-loss simulation verified publication failure
  recording and credential redaction.
