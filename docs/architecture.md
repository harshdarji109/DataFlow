# Architecture and data model

DataFlow is a local, layered desktop application. Python 3.12–3.14 (64-bit) hosts PySide6/Qt
Widgets; Qt worker threads keep lengthy work off the event loop. The source
readers preserve raw values and validate headers. openpyxl handles XLSX; DuckDB
handles Parquet and analytical run persistence; SQLite stores workspace metadata.
The rule engine uses typed Python data structures and exact integer paise for
money. Qt timers dispatch persistent local schedules; PyInstaller creates a
Windows onedir application containing runtime libraries. No web backend,
remote database, login server or internet service is required.

## Component diagram

```mermaid
flowchart TD
    U[User] --> UI[PySide6 desktop pages]
    UI --> W[Qt worker tasks]
    UI --> M[Project and pipeline storage]
    M --> S[(SQLite metadata)]
    W --> R[Readers and fingerprint checks]
    R --> F[CSV / XLSX / JSON / Parquet / SQLite snapshot]
    R --> P[Profile and join engine]
    R --> E[Rule engine and dependency ordering]
    P --> UI
    E --> A[Run lifecycle and audit]
    A --> D[(DuckDB run snapshots)]
    D --> Q[Grouped analytics]
    D --> X[Export and quality reporting]
    Q --> UI
    X --> O[CSV / XLSX / Parquet / HTML]
    T[Qt timer and schedule store] --> W
    A --> L[OS project execution lease]
```

## Execution and recovery sequence

```mermaid
sequenceDiagram
    actor User
    participant UI as Desktop
    participant Run as Runner
    participant Source as Reader
    participant DB as DuckDB
    User->>UI: Run saved version
    UI->>Run: Background execution
    Run->>Run: Acquire project lease; reconcile stale attempts
    Run->>DB: Record running attempt
    Run->>Source: Validate source fingerprint and load data
    Source-->>Run: Rows and schema
    Run->>Run: Validate and apply ordered rules
    alt Success
        Run->>DB: Transactionally publish snapshot and audit
    else Failure or cancel
        Run->>DB: Record failure or cancellation
    end
    Run-->>UI: Status and run ID
    UI-->>User: History, dashboard, reports
```

If the process terminates, Windows releases its file lock. The next startup or
execution can mark a previously running attempt failed and reconcile scheduled
occurrences; it cannot overwrite an existing completed snapshot. Linked completed
runs reconcile as completed; unknown/interrupted occurrences fail without retry.

## Logical entity relationships

The local catalog has registered_projects and preference. Each registered
workspace contains project.sqlite and analytics.duckdb. The following diagram
shows logical relationships, including links across databases (not cross-database
foreign-key constraints).

```mermaid
erDiagram
    REGISTERED_PROJECTS ||--|| PROJECTS : locates
    PROJECTS ||--o{ SOURCES : owns
    PROJECTS ||--o{ PIPELINES : owns
    PIPELINES ||--o{ PIPELINE_VERSIONS : versions
    SOURCES ||--o{ PIPELINE_VERSIONS : input
    PIPELINE_VERSIONS ||--o{ SCHEDULES : targets
    SCHEDULES ||--o{ SCHEDULE_OCCURRENCES : records
    PIPELINE_VERSIONS ||--o{ RUNS : executes
    RUNS ||--o{ RUN_LOGS : records
    RUNS ||--o{ REVIEW_EVENTS : records
    RUNS ||--o{ ROW_OUTCOMES : tracks
    RUNS ||--o{ QUALITY_COLUMNS : summarizes
    RUNS ||--o{ CLEAN_SNAPSHOT_ROWS : publishes
    SCHEDULE_OCCURRENCES |o--o| RUNS : links
```

| Store | Tables / responsibilities |
|---|---|
| Catalog SQLite | registered_projects, preference |
| Project SQLite | projects, sources, pipelines, pipeline_versions, schedules, schedule_occurrences |
| DuckDB | dataflow_identity, runs, run_logs, review_events, row_outcomes, quality_columns, per-run clean snapshot tables |
| Files | Referenced original data, generated join CSV/audit JSON, exported reports, persistent execution lock |

SQLite pipeline versions retain rule definitions, source reference and graph
metadata. DuckDB stores the run's source/version metadata and dynamically typed
clean snapshot; the audit retains original/working row values and reason codes.
Checks use parameterized queries, source fingerprints, safe output-path checks,
and atomic publication. Refer to source modules for physical schema details.

## Limitations
The dependency graph orders rules over one dataset, not separate branch
datasets. Joins are conservative one-to-one operations published as saved
sources. Exact scans, joins and the engine require memory proportional to the
data. Schedules require the app and laptop to be running. No cloud service,
multi-user collaboration or distributed ETL is implemented.

## Phase 1 extensions

Bulk import reuses the common input readers and registers an appended dataset
as a project-local CSV. `import_batches` in project SQLite records its digest,
selected input revisions, column mappings and contiguous row-origin ranges.
Each input revision identity incorporates the source path, fingerprint and
read options. Publication uses the project execution lease and a transaction
that records the source and batch together. A staged file is verified before
registration and an identical retry reuses the original batch.

SQL Workspace materializes selected raw source or completed snapshot data into
an isolated in-memory DuckDB session. It checks the statement type before
execution, disables external access and extension loading, and uses bounded
input/results and a cooperative deadline. Its `sql_queries` metadata table
stores named queries, selected dataset identifiers and execution history. The
actual project databases remain outside the user query connection.
