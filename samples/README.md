# Sample datasets

Synthetic, shareable Stage B datasets:

- `sales.csv`: the six-row specification example. Profile: 6 records, 4 columns,
  1 exact duplicate, 0 missing cells, 5 distinct order IDs, 2 product variant groups.
  Negative quantity is valid integer data; business-rule validation comes later.
- `attendance.csv`: 5 records, 3 columns, one blank Status, one invalid Date,
  3 distinct text student IDs (`001`, `002`, `003`), one Status variant group.
- `attendance.xlsx`: the same attendance data plus a Summary worksheet, for
  demonstrating worksheet selection and preserving leading-zero text IDs.

These samples have no personal or business data. Preview and profile never alter them.

Stage C engine demonstration uses the same files without modifying them. Sales
pipeline: six input rows, four accepted, two excluded, ten units and INR 4,300.00.
Attendance pipeline: five input rows, three accepted, two excluded; `001` and `002`
remain text. Run `Verify-StageC.cmd` from the project folder to see the results.
Keep personal and business datasets outside the source repository.
