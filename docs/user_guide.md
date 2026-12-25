# DataFlow user guide

## Installation and first use

On a Windows x64 PC, extract the distributed DataFlow folder and open
`DataFlow.exe`. Keep the `_internal` folder beside the executable. The unsigned
package includes its Python runtime and uses local databases. Developers can
build it from source or use `Setup-DataFlow.cmd` and `Run-DataFlow.cmd`.

## Standard workflow

1. **Projects:** create a workspace in a writable folder, or register an existing
   workspace by selecting its project.sqlite. Use a descriptive name. Archive
   hides a project from active use; it does not delete data.
2. **Import data:** browse for CSV, XLSX, flat JSON, scalar Parquet or a closed
   SQLite snapshot; set encoding/delimiter/header or sheet/table as appropriate.
   Preview, then save the source. A source is referenced, not copied: keep the
   original path available. Do not edit source files between saving and running.
3. **Data profile:** run a full scan; inspect missing, invalid, duplicate,
   distinct and spelling-variant counts. Choose a column to view issue examples
   and optionally set its expected type/date interpretation.
4. **Pipelines:** select a saved source, add cleaning/validation/transformation
   steps, adjust parameters and check the before/after sample. Sales and
   attendance examples provide ready-made rules for the supplied sample files.
   Saving a new version pins the source path, contents fingerprint and import
   settings. Keep the original file available to rerun that version. Select
   **Use the latest saved source on each run** for workflows that should use
   updates saved in **Import data**. This also applies to scheduled runs.
   Versions saved before source pinning continue to use the latest saved source.
5. **Run history:** execute a saved version and follow its progress. Select a run to inspect
   accepted rows, exclusions, flags and step logs. The HTML quality report
   includes per-column quality statistics.
6. **Dashboard:** choose a completed run, grouping, aggregation and optional
   exact-value filter. Review totals and grouped values; the chart shows the
   top ten groups. The grouped table shows 100 groups per page.
7. **Reports & exports:** select the completed run and export clean or review
   data to CSV/XLSX/Parquet, or an HTML quality report. Pick a new output path.
   Never overwrite an imported source or project database. Prefer XLSX when
   opening text fields in spreadsheet software.
8. **Dataset joins:** select two saved sources and respective keys, choose a
   join mode and compute. Blank keys do not match; ambiguous duplicate keys
   are excluded and audited. Publish the joined data as a new source.
9. **Open graph:** arrange and connect processing rules in **Pipelines**.
   Connections express dependencies on one working dataset. Apply the graph,
   then save a new pipeline version.
10. **Schedules:** select a saved version and start time; set repeat minutes or
    0 for once. Keep DataFlow running and inspect the occurrence history.

## Import and profile details

- Preview shows up to 100 records. For CSV, use header row 1 for the first
  record or 0 for a file without headers. The reader preserves text IDs such
  as `001`.
- XLSX previews use cached formula results. Use **Load sheets / tables** to
  choose a worksheet or a table in a closed, checkpointed SQLite database.
- A full scan counts exact duplicates across whole rows. It treats blanks and
  whitespace as missing and omits them from distinct counts. Column type and
  date overrides are stored with the saved source.

## Bulk import

1. Open **Import data > Bulk import** and add CSV/XLSX files individually or
   from one folder (its immediate files, sorted by name). Set the worksheet
   and header row for each file, and the encoding and delimiter for CSV files.
2. Choose **Inspect files** to verify their contents and show input row counts.
   In **Column mapping**, edit target column names to align equivalent fields.
   Remaining distinct columns are included in first-seen order; absent values
   are blank. Target names must be nonempty and unique within each input.
3. Preview the first 100 combined records and publish under a descriptive name.
   The project stores a managed CSV, along with each input's fingerprint,
   read options and output row range. Retrying an identical named batch reuses
   its existing saved source if its content still matches.
4. View **Batch origins** for a saved bulk source in Import data, or use it in
   Data profile, Pipelines, Dataset joins and SQL Workspace like any saved
   source. The source files are read without modification. Changed files must
   be inspected again before publication. Cancel an active inspection or
   publication with **Cancel operation**.

## SQL Workspace

1. Open **SQL Workspace** and check saved sources or completed runs in the
   dataset browser. Select a dataset to inspect its columns and copy its SQL
   table name. **Use SELECT** inserts a starter query for that dataset.
2. Write one read-only SELECT or WITH query and choose **Run query**. Raw source
   columns are presented as text to preserve identifiers and original values;
   use `CAST` or `TRY_CAST` for numeric calculations. Completed run columns use
   their saved storage types. Case-insensitively conflicting column names are
   given unique SQL aliases in the browser.
3. Query results show 100 rows per page, up to 10,000 rows and 200,000 result
   cells. The workspace accepts up to two million input cells and uses a
   30-second execution deadline with cancellation checkpoints, a DuckDB
   memory setting of 256 MB and no temporary spill files. These are working
   limits for the local SQL feature, subject to the available system resources.
4. Save named queries or load a recent query from history (the latest 100
   executions). SQL runs in an isolated in-memory database containing only
   selected data; external file access, extension loading and modifying
   statements are disabled. Query cancellation and errors are recorded.
5. Export the displayed result as CSV, XLSX or Parquet. A capped result export
   includes the retained rows shown in the workspace. Registered source files,
   pinned inputs and original bulk input files are protected from replacement.

## Guided demo

Choose **Try sample project** on Overview to run the sales example. The run
accepts four of six input rows. To check revenue, open **Dashboard**, group by
**Product**, select **Revenue paise** as the measure, and choose **sum**. The
expected total is 430,000 paise (INR 4,300).

For the Excel workflow, import `samples/attendance.xlsx` and select the
**Attendance** sheet. Load the Attendance example in **Pipelines**, then save
and run it. The run accepts three of five input rows and retains text IDs
such as `001`.

## Troubleshooting and recovery

| Symptom | Action |
|---|---|
| Source changed or not found | Restore the original file or save its current version as a source and review the pipeline schema. |
| Duplicate/unrecognized headers or invalid format | Correct a separate copy of the data and preview again. |
| SQLite WAL/journal exists | Use a closed/checkpointed snapshot; do not import a live database. |
| Another execution is active | Wait until the other run or application instance finishes. |
| App stopped mid-run | Relaunch; interrupted attempts are failed, previous completed results remain. Inspect the error then rerun explicitly if appropriate. |
| Export refused | Choose a fresh output path that is not an input or database. |
| Parquet columns conflict | Choose CSV or XLSX, or rename one of the displayed columns and run a new pipeline version. |
| Join workspace path is too long | Close DataFlow, move the workspace to a shorter path, and reopen it from Projects. |
| Schedule did not run | Keep the application open, the laptop awake, and check enabled status and due time. |
| App will not launch from distribution | Extract the entire folder, not just DataFlow.exe. Developers can run the verification script. |

Back up entire project folders when no runs are active. Inputs stored inside
the workspace move with it. Include external inputs separately. To relink a
moved external file, select the saved source in **Import data**, browse to its
new location, preview it, and save it. Pinned versions can use the new location
if the contents and import settings match. Do not delete the execution lock
file or edit database tables manually. Move a workspace only when DataFlow is
closed, then register it again. For older workspaces with absolute paths,
reopen the moved folder in its original catalog to update those paths.
Data stays on the device. The application is intended for single-user desktop use;
the engine is in-memory and does not guarantee unlimited dataset size.
