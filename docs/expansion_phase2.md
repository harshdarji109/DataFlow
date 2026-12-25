# DataFlow expansion — Phase 2

Release 0.29.0 adds SchemaGuard for registered file and local table sources and
an explainable Data Quality assistant.

## SchemaGuard

Open **Prepare > SchemaGuard**, choose a registered source and the current or a
candidate input file, and select **Check schema**. Set the worksheet/table and
header row as needed; CSV encoding and delimiter follow the saved source.

The comparison records added, removed and reordered headers, candidate file
fingerprints, possible renames, changed inferred types when a baseline profile
exists, and values that conflict with explicit expected types. A potential
rename is an advisory name/position match. The user confirms the mapping.

Saved source revisions include an identifier, fingerprint, read options,
ordered columns and expected type overrides. Full scans attach inferred
types to the verified revision. Schema inspection records comparisons in
project-local SQLite `schema_revisions` and `schema_checks` tables. Older
sources gain metadata when first inspected or updated; inferred type history
starts with a captured profile.

SchemaGuard preflights the candidate header against every saved pipeline
version referencing the source. It lists incompatibility details, direct
removed-column references, enabled schedule counts and whether an existing
pinned source is available. The existing fingerprint and pipeline preflight
checks continue to protect actual runs, including scheduled runs.

**Save candidate source** updates the current registered source after checking
its saved metadata and the candidate fingerprint under the project execution
lease. Confirm `new=old` mappings to prepend a rename rule and save a new
compatible pipeline version. Other missing dependencies must be addressed in
the pipeline editor. Historical pinned pipeline definitions and completed
snapshots are retained; replay still requires their verified source content.
Existing schedules continue targeting their saved version until changed.

## Data Quality assistant

Open **Data profile**, select a source and run a full scan. The quality score
combines three measurements:

| Component | Passing values / denominator |
| --- | --- |
| Completeness | Nonblank cells / all cells |
| Type validity | Valid nonblank cells / nonblank cells |
| Exact-row uniqueness | Non-repeated rows / all rows |

Adjust the three weights to calculate a weighted mean in the profile. Undefined
components with a zero denominator receive no weight; a score with no
applicable components is N/A. Type validity uses selected or inferred types,
and exact-row uniqueness counts raw repeated rows. Business constraints need
their own validation rules.

Choose **Review suggested rules** to review duplicate handling, missing fields,
invalid types and text-variant examples. Recognized email, quantity, unit price
and discount column names also suggest optional validation conventions. Select
rules and open a new unsaved pipeline draft. The existing rule editor supports
editing settings, comparing a sample before/after, saving and running.

Missing-value rules now support median (numeric) and mode (most frequent,
first observed on ties), in addition to existing policies. Median/mode require
observed values in a column containing missing cells. Compare-columns rules
support number, text and explicit-format date comparisons. Validate-product
rules check a reported total against two numeric operands and an optional
absolute tolerance, using decimal arithmetic.

Completed runs record quality comparisons in DuckDB `quality_scores`, inside
the same publication transaction as clean results. The stored before/after
comparison uses equal weights and the original expected/inferred types for
columns with the same name. Counts and component denominators appear in the
HTML quality report, and the Run history summary displays the score change.
Older completed runs remain supported with their existing quality statistics.

The database connector and migration-planning extension is scheduled for
Phase 4. Source byte history, dataset comparison and visual lineage form
Phase 3. Schema history in this release records metadata.

## Verification

The full automated suite passed 153 tests, including five new Phase 2 tests.
They cover schema differences, candidate compatibility, mapped pipeline
replay, quality calculations, statistical replacements, cross-column checks,
persisted results and the desktop suggestion workflow. Both new screens were
inspected with the native Windows Qt backend. All ten packaged acceptance checks
passed in the rebuilt Windows executable, including SchemaGuard and Data Quality.
