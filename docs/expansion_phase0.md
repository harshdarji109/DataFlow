# DataFlow expansion — Phase 0 foundation

**Baseline:** DataFlow 0.27.0, Git commit `addee85`, 25 December 2026.

The first expansion phase will add bulk import and a SQL Workspace. This
foundation establishes a reproducible release reference and defines how the
new features will preserve existing project data and processing behavior.

## Baseline verification

| Check | Result |
| --- | --- |
| Python runtime | 3.13.18, 64-bit |
| Environment diagnostics | Passed |
| Dependency compatibility (`pip check`) | Passed |
| Native Windows Qt launch check | Passed |
| Ruff | Passed |
| Existing automated suite | 128 passed |
| Phase 0 fixture and compatibility tests | 4 passed |
| Full suite after Phase 0 | 132 passed |
| Packaged release recheck | All six acceptance checks passed |

The packaged sales example has six input rows, four accepted, two excluded and
430,000 paise in revenue. The Excel attendance example has five input rows,
three accepted and two excluded. The packaged release also checks exports, joins,
scheduling and desktop startup. The existing v0.27.0 executable was rechecked
in an isolated workspace with a system-only PATH. Its result is recorded in
`build/qa/p0-pkg-69f30b14/release-check.json`.

The local development environment was initially missing pip. Python's bundled
`ensurepip` installed pip 26.3.1 and the dependency check then passed. Installed
application dependencies and pinned versions were retained.

## Reusable test fixtures

The pytest fixtures in `tests/conftest.py` create the following datasets in
isolated temporary workspaces. Their expected contents are checked by
`tests/test_phase0_foundation.py`.

| Fixture | Data and expected behavior | Intended future use |
| --- | --- | --- |
| `phase0_sales_workbooks` | Three 100-row Excel files; reordered headers, an optional missing Region column, and a separate renamed/removed-column revision with an invalid quantity | Bulk import, SQL, SchemaGuard and quality |
| `phase0_dataset_revisions` | Two CSV versions with two added, one removed, three modified and one unchanged key; a third version with an ambiguous duplicate key | DataTime and change detection |
| `phase0_join_inputs` | Orders and details containing matched, unmatched, blank and duplicate keys | Multi-source pipelines and lineage |
| `phase0_legacy_workspace` | Original v0.27.0 source, SQLite metadata and DuckDB results with one completed scheduled run | Upgrade compatibility, replay and historical results |

`tests/fixtures/v027_workspace.json` freezes a synthetic workspace produced by
the actual baseline engine. It includes the source bytes, SQLite application
ID, schema and data, and each DuckDB table's DDL and records. The historical
run's workspace-local source path is made relative for portability. No user
project data is included. The fixture rebuilds a temporary workspace with
parameterized DuckDB inserts and registers it through the normal ProjectStore
entry point. This fixed reference lets future tests open a real pre-expansion
schema even when the implementation and current sample data evolve.

The compatibility test checks the source fingerprint, pinned pipeline,
completed run results, review records, step logs, quality statistics and saved
schedule history. It reopens the project, reruns its original pipeline and
verifies the prior completed snapshot and source bytes remain intact.

## Source revision contract

The following contract guides Phase 1 and later source revision storage.

- `source_id` remains the durable identity of a registered source. A revision
  receives a distinct `revision_id` within that source's history.
- Each captured revision records the SHA-256 content fingerprint, exact read
  options, ordered columns, type overrides, capture time and source path or
  managed content reference. A future schema profile records inferred types
  separately from user-defined expected types.
- A registered path and a managed immutable revision represent different
  lifecycle states. Pinned pipelines continue to verify their saved content
  and settings; follow-latest pipelines resolve the currently saved source.
  Historical source recovery requires a captured copy or the original bytes.
- Identical content and read options can share a stored payload. A change in
  options, such as sheet or header selection, must distinguish the revision
  even when the underlying file bytes match.
- Managed workspace paths should be relative so a relocated project can
  resolve its own source files. Verify fingerprints before using or publishing
  a revision.

## Derived datasets and row origin contract

- A derived dataset is a new, independently registered dataset or managed
  revision with an ordered schema, stable identity and recorded inputs.
- Existing `Dataset` rules continue to use unique, one-based `source_row`
  values in their own dataset and preserve the original/working value tuples.
  Business identifiers such as Order ID can be duplicated or missing.
- An origin link relates `(derived_revision_id, output_row)` to
  `(input_revision_id, input_row)`. The input revision identifies the exact
  file/table, selected sheet, read options and fingerprint. Row numbers are
  logical data records under those options, following the current readers.
  Physical worksheet cell references can be stored as additional metadata
  when available.
- Append operations assign unique output row numbers and preserve the one
  original input link per row. Joins record all contributing input links,
  including which input port each origin belongs to. Chained transformations
  retain those links; exclusions keep their review records.
- Capture output schema and origin mappings before registration. Stage files
  and metadata, verify the inputs again at publication, and complete or clean
  up failed operations consistently. Retried operations must not register a
  duplicate batch. Use the existing project execution lease where shared
  workspace writes need coordination.

## Compatibility and schema changes

SQLite currently verifies the project database application ID and schema
version through `storage/metadata.py`. Existing project, source, pipeline,
schedule and analytics stores already create optional tables lazily and handle
older formats. The new feature tables will follow that approach.

- Introduce source revision and batch metadata with bulk import in Phase 1.
  Introduce comparison, lineage and workflow entities with their respective
  features. The legacy workspace fixture verifies each additive change.
- Keep existing table and record identities, and use explicit column lists
  for writes to tables that gain fields. Create tables or add columns inside
  the same metadata transaction as their first required operation when
  possible. Ensure repeated initialization succeeds after a restart.
- If a later migration changes a schema version, update the version check
  and migration together. Verify the application ID before migrating and
  support reading existing version-1 workspaces. Maintain the frozen fixture
  and the earlier-schema tests in `tests/test_stage_e.py`.
- Keep current one-dataset pipeline execution and its row reconciliation
  invariants. The multi-source workflow phase will introduce per-node data
  outputs and explicit node count reconciliation for joins and branches.
- Preserve completed DuckDB snapshots and publish new ones transactionally.
  Existing snapshot protection and recovery tests continue to serve as
  regression checks for future lineage and workflow changes.

Phase 0 defines these contracts and adds fixture coverage. Production database
changes begin with the features that require the corresponding storage.

## Reproducing the checks

Run the following from the repository root in PowerShell. Use a unique short
temporary test path to reproduce Windows path-length tests reliably.

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe main.py --check-environment
$env:QT_QPA_PLATFORM = 'windows'
.\.venv\Scripts\python.exe main.py --smoke-test
$env:QT_QPA_PLATFORM = 'offscreen'
$runTemp = 'build/qa/p0-' + [guid]::NewGuid().ToString('N').Substring(0,8)
.\.venv\Scripts\python.exe -m pytest -q --basetemp $runTemp
.\.venv\Scripts\python.exe -m ruff check .
```

The next milestone is bulk import, followed by the read-only SQL Workspace.
