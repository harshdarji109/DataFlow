# Stage C engine contract (Phases 8–13)

## Scope

This stage implements processing independently of Qt, storage and reports. Stage B
saved CSV/XLSX sources can be loaded without altering their bytes. Existing projects
are not migrated and no result database is created at this stage. A later integration
stage will configure and save pipeline versions, run them from the UI, publish completed
results and show run history, review records and analytics.

## Processing model

- `Dataset` holds ordered, immutable rows. Each `DataRow` has a 1-based source-data
  row number, an original tuple and a working tuple. Header names and original
  columns are kept separately so renaming or deriving fields cannot erase lineage.
- `load_dataset` reads raw values through Stage B's reader contract. `run_source`
  loads a saved source using its selected options, columns and SHA-256 fingerprint.
  Changed or unavailable input causes a failure. Profile type overrides remain
  advisory; actual validation and conversion must be explicit pipeline steps.
- Every rule accepts a `Dataset`, a JSON-compatible configuration dictionary and
  a step ID, returning a `RuleResult` with the new dataset, review events and notes.
- Exclusion removes a row from subsequent steps but retains a `ReviewEvent` with
  the original and current values, step, reason, column and optional related row.
  A flag does not remove a row. Review reason codes distinguish duplicate, key
  conflict, missing, invalid, filtered, filter-invalid, calculation/cast error and outlier.
- Exact duplicate comparisons use current working values; to compare original raw
  records, place the duplicate step first. If a selected key repeats with other
  fields different, the default flags the conflict and retains both; explicit
  `key_conflicts: "exclude"` keeps the first key occurrence.
- A blank or whitespace-only string or `None` is missing. Zero is never missing.

## Operations and example parameter objects

| Operation | Example parameters | Effect |
| --- | --- | --- |
| `duplicates` | `{}` | Compare every field, keep first exact occurrence |
| `duplicates` | `{"columns":["Order ID"],"key_conflicts":"flag"}` | Flag non-identical repeated keys, exclude exact duplicates |
| `missing_values` | `{"columns":["Status"],"action":"exclude"}` | Exclude row with selected blank field |
| `missing_values` | `{"columns":["Status"],"action":"replace","value":"Unknown"}` | Set selected blanks to explicit value |
| `missing_values` | `{"columns":["Status"],"action":"keep"}` | Preserve missing values |
| `validation` | `{"column":"Quantity","check":"type","type":"Integer","required":true}` | Require integer values |
| `validation` | `{"column":"Quantity","check":"range","min":"1"}` | Numeric inclusive lower bound |
| `validation` | `{"column":"Date","check":"date","date_format":"%Y-%m-%d"}` | Parse expected date format |
| `validation` | `{"column":"Student ID","check":"regex","pattern":"[0-9]{3}"}` | Full-string pattern validation |
| `validation` | `{"column":"Status","check":"allowed","values":["Present","Absent"]}` | Exact allowed text values |
| `validation` | `{"column":"Status","check":"required","on_failure":"flag"}` | Flag rather than exclude blank |
| `transformation` | `{"mode":"text","columns":["Product"],"operation":"map","mapping":{"mouse":"Mouse","keyboard":"Keyboard"}}` | Apply explicit case/space-insensitive spelling map |
| `transformation` | `{"mode":"rename","mapping":{"Quantity":"Units"}}` | Rename columns (reject duplicate names) |
| `transformation` | `{"mode":"filter","column":"Units","operator":"gt","value":"0"}` | Retain positive numeric rows and log filtered-out rows |
| `transformation` | `{"mode":"derive","new_column":"Revenue paise","left":"Quantity","right":"Unit price","operator":"multiply","factor":"100","type":"Integer"}` | Compute exact integer paise |
| `transformation` | `{"mode":"cast","column":"Date","type":"Date","date_format":"%Y-%m-%d"}` | Convert valid values explicitly, review conversion failures |
| `outliers` | `{"column":"Quantity","method":"iqr","threshold":"1.5"}` | Flag numeric values beyond IQR fences |
| `outliers` | `{"column":"Quantity","method":"zscore","threshold":"3"}` | Flag absolute population Z-score above 3 |

Other supported text operations are trim, lower, upper and title. The spelling map
preserves approved capitalization and trims unmapped values. Filter predicates are
equals, not_equals, contains, gt, gte, lt, lte, missing and not_missing; invalid
numeric comparisons receive an explicit exclusion reason. Text equality is exact.
Validation skips missing values unless required or `check: "required"` is specified.
Date validation rejects ambiguous dates without an explicit format. Derived arithmetic
supports add, subtract, multiply and divide with a column or constant on the right.
It uses Decimal, supports 38 significant digits (adjusted exponent within +/-308),
rejects inexact integer calculations and division by zero. Nonterminating Decimal
division uses 38 significant digits. There is no evaluation of arbitrary expressions.
For money, supply decimal prices and an explicit factor of 100 with Integer output
when exact conversion to integer paise is required.

Outlier IQR uses linearly interpolated quartiles, at least 4 numeric observations,
and strict outside-fence comparisons. Z-score uses population standard deviation,
at least 2 numeric observations, and does not flag zero-deviation columns. Missing
and nonnumeric values are skipped with a note. Both methods retain every row and
produce advisory flags, so outlier status is distinct from exclusion.

## Pipeline API

```python
from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.pipeline import run_pipeline

dataset = load_dataset("samples/sales.csv")
result = run_pipeline(dataset, sales_steps())
assert result.input_count == 6
assert result.accepted_count == 4
assert result.excluded_count == 2
assert sum(row["Revenue paise"] for row in result.clean.records()) == 430000
```

`Step(step_id, operation, params, depends_on, enabled)` has a JSON-compatible
`to_dict`/`from_dict` definition. `validate_pipeline` builds a NetworkX directed
acyclic graph, rejects missing dependencies, duplicate IDs, unknown rules and
cycles, and preflights each enabled rule against the evolving schema. Stable
topological order uses the supplied list order as the tie-break. Dependencies
specify ordering of steps on one working dataset, not a multi-input branching
graph. Disabled steps occupy their ordering position but do not change data.

`run_pipeline` returns `PipelineResult.clean`, `review`, `step_logs` and `outcomes`.
Each log gives input/output counts, exclusions, flags, filtered count, status,
elapsed milliseconds and notes. A row has exactly one final accepted/excluded
outcome; it can also have one or more flags or an exclusion after a flag. Excluded
rows cannot re-enter the pipeline. A run cannot publish a partial result on failure.
`is_cancelled` and `on_step` callbacks allow future Qt integration; cancellation is
cooperative at extraction checkpoints and step boundaries, not mid-rule. Execution
and exact duplicates use in-memory data, so large-file limits are still unmeasured.

## Verification

Run `Verify-StageC.cmd` or use the environment's Python with
`-m dataflow.engine.demo` and `-m pytest -q tests/test_rules.py tests/test_pipeline.py`.
These examples are read-only. Tests cover independent rules, source preservation,
two domains (attendance CSV and XLSX), JSON replay, graph validation, preflight,
disabled steps, saved-source fingerprints, row reconciliation and cancellation.
