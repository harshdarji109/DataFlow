# DataFlow expansion — Phase 3

Release 0.30.0 implements DataTime and visual Data Lineage.

## DataTime

`RevisionStore` captures verified source bytes in a managed workspace directory.
Source revision IDs reuse the Phase 2 schema identity, including the source ID,
fingerprint, read options, ordered columns and expected overrides. The engine
checks the source before and after copying, deduplicates verified payloads, and
uses relative paths and shorter filenames when Windows path limits require them.

SQLite `managed_revisions` records the captured content reference and original
metadata. `revision_settings` enables opt-in capture at future source saves.
Schema-only metadata from earlier releases remains available to SchemaGuard;
historical input bytes become recoverable once captured or supplied.

The comparison service loads two captured revisions or completed run snapshots.
It identifies schema differences and added, removed and modified keyed records,
while grouping blank and duplicate keys as ambiguous. Exact-row comparison
uses occurrence counts and aligns values by column name. The UI includes
before/after quality summaries, paginated differences, selected field values
and CSV/XLSX/Parquet export. Comparisons use textual cell representations from
the existing readers and run snapshots, and memory scales with selected data.

Restore creates a fresh project source. Captured inputs retain their original
bytes and settings. A restored completed run publishes its accepted values to
a CSV and keeps a mapping from that CSV's logical rows to the original run
source rows. The original revision or run remains accessible.

The retention review only offers older revisions beyond the selected keep
count that have no known current, pipeline, run, join, bulk or restore reference.
Explicit confirmation is required before removal. Payloads shared by retained
revisions are kept. The application verifies eligibility again before removal.

## Data Lineage

During real pipeline execution, each transformation or missing-value rule is
compared against the previous working dataset. Changed fields record the recipe
step, source row, operation, input columns, before/after value types and values.
Renames and derived fields are recorded separately; derived events include their
operands and arithmetic settings. `field_changes` and `lineage_runs` are
published inside the completed run's DuckDB transaction, alongside the existing
row outcomes and review events.

New joined sources persist row links for both sides in `join_lineage`; the
existing bulk manifests preserve input revision and row-range provenance.
`restored_sources` and `restored_run_sources` retain restoration relationships.
The trace service follows these links recursively from a run's verified source
metadata. Existing joined files may use their legacy audit manifest when the
recorded joined content still matches its fingerprint. Older runs retain
available row outcomes, review details and source metadata.

The visual Lineage page displays input origins, pipeline version and steps,
completed run and recorded downstream exports. Users can search a selected
completed run for a data value, trace a source data row and review field
changes, final values and review events. Exports of completed runs and quality
reports are recorded in `lineage_exports`. Audit details can be exported.

## Verification scope

All 160 automated tests passed. Ruff, dependency compatibility and native
Windows startup passed. The DataTime and Lineage screens were also inspected
with the native Windows Qt backend.

- Managed revision capture, automatic capture on re-registration, exact
  restoration, comparison counts, duplicate-key conflicts, reference-aware
  pruning, source protection and project reopening.
- Chained bulk/join origins, restored run origins, changed and derived fields,
  export events, older run lineage and transactional cancellation.
- Desktop navigation, source capture and comparison, and the visual row trace.
- Release acceptance now includes DataTime and Data Lineage alongside the
  previous ten checks. All twelve passed in the rebuilt Windows package.

The next milestone is Phase 4, multi-source Pipeline Studio and live database
connectors.
