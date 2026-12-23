# Presentation outline and viva preparation

## Presentation (10–12 minutes)

| Slide | Main point | Show |
|---|---|---|
| 1 — Title | DataFlow: automated data engineering and analytics | Team, programme, mentor |
| 2 — Problem | Manual data cleaning is repetitive and hard to audit | Raw six-row sales example |
| 3 — Objectives | Reliable preparation, traceability and reusable workflows | Source-to-report workflow |
| 4 — Technologies | Python, PySide6, SQLite, DuckDB, openpyxl, PyInstaller | Layered architecture diagram |
| 5 — Design | Metadata separated from immutable run snapshots | Logical ER diagram |
| 6 — Implementation | Versioned rules, validation, row lineage, execution lease | Sequence diagram |
| 7 — Live demonstration | Sales input 6; accepted 4; excluded 2; INR 4,300 | Profile, pipeline, dashboard |
| 8 — Advanced functionality | Joins, graph dependencies and schedules | Sample join and visual editor |
| 9 — Testing and performance | Correctness, recovery and measured workload | Native test log and benchmark table |
| 10 — Scope and conclusion | Local single-user platform with clear growth path | Packaged app and future scope |

Two-person suggestion: member one covers problem, objectives, stack, architecture
and data import; member two explains pipeline, audit, demo, testing and limitations.
Both should understand the whole workflow and the actual implementation.

## Reliable live demo checklist
Open the app before presenting. Create a fresh demo project, import sales.csv,
scan, load the Sales example, preview, save and run. Show the duplicate and
negative-quantity review, dashboard total, then export to a new filename. Show
attendance.xlsx and its text IDs if time allows. Show the sample full join, or
the graph and a one-time schedule if there is time; keep a completed run
available as fallback. Never depend on faculty internet access. Bring the entire
packaged folder, samples and a copy of the report. Test the destination PC
before the presentation.

## Viva questions and concise answers

1. **What is ETL?** Extract data, transform it for a target purpose, and load the
   result. Here sources are read, rules applied, and run snapshots persisted.
2. **Why this project?** It addresses repeatable data preparation and explains
   which rows were accepted, rejected or flagged rather than hiding changes.
3. **Why Python and Qt?** Python supports data-processing logic and testing;
   PySide6 provides native desktop widgets and background worker mechanisms.
4. **Why two databases?** SQLite manages project and configuration metadata.
   DuckDB provides local analytical snapshots and Parquet operations.
5. **Does DataFlow alter original files?** No. Fingerprints detect changed
   sources; exports are separate and source/database paths are protected.
6. **What is a pipeline version?** An immutable saved configuration that captures
   the source and rules so past runs can be identified and audited.
7. **How is quality assessed?** Full-scan counts for missing, duplicates,
   invalid values, distinct values and text variants; rules decide actions.
8. **How are monetary values handled?** The sales example calculates integer
   paise to avoid binary floating-point rounding in revenue.
9. **How do joins work?** Exact key equality, selectable join mode, no blank-key
   matches; ambiguous duplicate-key rows are audited and excluded.
10. **What does the graph represent?** Dependencies among rules, ordered
    topologically; not parallel branches producing separate datasets.
11. **How does scheduling work?** A Qt timer claims persistent due occurrences
    and runs saved versions while the app remains open.
12. **What if a run crashes?** The OS releases the execution lease; recovery
    marks interrupted attempts failed, retaining prior completed snapshots.
13. **How is performance evaluated?** Measured read, engine and end-to-end
    persistence times on synthetic sales datasets with asserted results.
14. **How do you test?** pytest/pytest-qt cover rule, storage and UI behavior;
    Ruff checks code; the bundled executable runs an isolated acceptance test.
15. **Does the recipient need Python?** The Windows onedir distribution bundles
    the runtime; keep its internal folder. A separate-PC compatibility test
    is still important.
16. **What are limitations?** In-memory processing, conservative joins,
    single-dataset dependencies and local scheduling only.
17. **What makes this different from a spreadsheet?** Stored rules, versioning,
    explicit audit records, reproducible outputs and the integrated workflow.
18. **Is this AI or machine learning?** No claim of AI is made. It implements
    deterministic data-engineering rules and descriptive analytics.

Use the measured figures and actual source code, not invented performance
claims. This is a presentation-ready outline and speaking guide, not a formatted
institutional slide deck.
