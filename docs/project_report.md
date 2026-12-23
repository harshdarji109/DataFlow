# MCA project report — DataFlow

**Title:** DataFlow — Automated Data Engineering & Analytics Platform
**Release:** 0.27.0 (Stage F, Phase 27)
**Programme:** Master of Computer Applications

## Abstract
DataFlow is a Windows desktop project for preparing structured data for
analysis. It combines import, profiling, configurable validation and cleaning,
versioned transformations, execution logs, analytics and reusable exports.
Instead of repeatedly editing spreadsheets, users define transparent rules,
retain original source data and review exceptions. Local storage supports
reproducibility without requiring a server.

## Problem statement and significance
Raw data often contains duplicates, missing values, inconsistent text,
invalid dates or quantities, and incompatible source formats. Manual cleaning
is repetitive, hard to audit and susceptible to errors. Raw data should remain
intact while processing decisions and results are traceable. DataFlow addresses
this need with a local, reusable pipeline workflow.

## Objectives
- Support structured file/database snapshots and data-quality profiling.
- Provide configurable cleaning, conversion, validation and transformations.
- Preserve source data, immutable pipeline versions and row-level audit details.
- Provide run history, summaries, reports, reusable outputs and local schedules.
- Deliver a tested standalone Windows application and a reproducible demo.

## Existing and proposed approaches
Manual spreadsheets are familiar and flexible, but processing often depends on
repeating fragile steps without persistent lineage. A general-purpose scripted
ETL workflow is powerful but requires programming. DataFlow offers a focused,
no-code desktop workflow with rule configuration, versioning and review
records. It is not intended to replace enterprise orchestration or BI platforms.

## Scope and requirements
Intended users include students, analysts, small teams and individuals who
work with structured offline data. Functional modules are project management,
import, profiling, rules, pipeline creation, background execution, run history,
dashboard, reports, joins, graph editor and schedules. Nonfunctional goals
include local privacy, repeatability, responsiveness, source protection and
recoverability. The packaged target is Windows x64; development uses Python
3.13 x64, VS Code and the project virtual environment.

## Methodology and implementation
Stages A–F followed incremental development and verification. Python and
PySide6 provide the desktop and worker orchestration. SQLite manages project
metadata and versions; DuckDB stores analytical snapshots and reads/writes
Parquet; openpyxl reads/writes Excel. The custom Python engine handles the
individual rule operations and types. PyInstaller bundles a standalone release.
pytest, pytest-qt and Ruff verify behavior and style. See the architecture
document for component, sequence and entity relationship diagrams.

An imported source is identified by its path, settings and fingerprint.
Profiling recommends types without mutating the file. The user configures
rules; a saved version is executed in dependency order. Each input row has an
outcome; review records explain flags and exclusions. A completed snapshot is
published transactionally. Dashboard measures derive from accepted rows;
exports produce separately saved files.

## Demonstration and validation
The synthetic sales example begins with six records, including a duplicate
and an invalid negative quantity. Four records are accepted, two excluded,
total quantity is ten and total revenue is INR 4,300. The attendance example
has five source rows, three accepted and two excluded, retaining text IDs with
leading zeros. The sample full join has three matched keys, five output rows
and five issue records. These expected results are asserted by the tests and
standalone acceptance check.

Test coverage includes import errors, rules, dependency cycles, persistence,
UI workflows, export protections, execution cancellation/recovery, joins and
scheduling. Performance is measured using a reproducible synthetic workload;
see benchmarks/results.json and development_status.md for observed timings.
Results are specific to the test laptop and workload, not universal limits.

## Future scope and conclusion
Potential extensions include streaming or out-of-core processing, additional
database connectors, true branching/merging pipelines, service-based scheduling
and collaborative administration. The current product focuses on local,
auditable structured-data preparation and analysis. It demonstrates data
engineering, database design, desktop development and software testing in
a single coherent MCA project.

## Supporting material
- User instructions: user_guide.md
- Diagrams and storage design: architecture.md
- Demo sequence and oral defense: demo_viva.md
- Implementation chronology and verification evidence: development_status.md
- Project-specific literature/reference sources: DataFlow_specs.pdf,
  MCA_Project_Ideas.pdf and the actual code/dependency documentation.

Add student names, enrollment numbers, guide, institution, academic year,
official declaration and bibliography format according to college requirements.
No institutional approval or external-PC validation is implied by this report.
