"""Runnable, read-only Stage C acceptance demonstration for the two synthetic domains."""

import argparse
from collections import defaultdict
from pathlib import Path

from dataflow.engine.dataset import load_dataset
from dataflow.engine.pipeline import Step, run_pipeline


def sales_steps():
    return [
        Step("exact-repeats", "duplicates"),
        Step("product-names", "transformation", {"mode": "text", "columns": ["Product"],
             "operation": "map", "mapping": {"mouse": "Mouse", "keyboard": "Keyboard", "usb cable": "USB Cable"}},
             ("exact-repeats",)),
        Step("quantity-type", "validation", {"column": "Quantity", "check": "type", "type": "Integer", "required": True},
             ("product-names",)),
        Step("quantity-positive", "validation", {"column": "Quantity", "check": "range", "min": "1", "required": True},
             ("quantity-type",)),
        Step("price-valid", "validation", {"column": "Unit price", "check": "range", "min": "0", "required": True},
             ("quantity-positive",)),
        Step("revenue", "transformation", {"mode": "derive", "new_column": "Revenue paise",
             "left": "Quantity", "right": "Unit price", "operator": "multiply", "factor": "100", "type": "Integer"},
             ("price-valid",)),
    ]


def attendance_steps():
    return [
        Step("exact-repeats", "duplicates"),
        Step("student-id", "validation", {"column": "Student ID", "check": "regex", "pattern": r"\d{3}", "required": True}),
        Step("status-text", "transformation", {"mode": "text", "columns": ["Status"], "operation": "map",
             "mapping": {"present": "Present", "absent": "Absent"}}),
        Step("missing-status", "missing_values", {"columns": ["Status"], "action": "exclude"}),
        Step("status-values", "validation", {"column": "Status", "check": "allowed", "values": ["Present", "Absent"]}),
        Step("valid-date", "validation", {"column": "Date", "check": "date", "date_format": "%Y-%m-%d", "required": True}),
    ]


def resource_samples():
    return Path(__file__).resolve().parents[2] / "samples"


def demo(domain):
    dataset = load_dataset(resource_samples() / f"{domain}.csv")
    result = run_pipeline(dataset, sales_steps() if domain == "sales" else attendance_steps())
    print(f"\n{domain.title()} - Stage C engine demo")
    for log in result.step_logs:
        print(f"{log.step_id}: {log.rows_in} -> {log.rows_out} rows; excluded {log.excluded}; flagged {log.flagged}")
    print(f"Input: {result.input_count} | Accepted: {result.accepted_count} | Excluded: {result.excluded_count}")
    for issue in result.review:
        print(f"Review row {issue.source_row}: {issue.step_id}: {issue.reason}")
    if domain == "sales":
        totals = defaultdict(int)
        units = 0
        for row in result.clean.records():
            totals[row["Product"]] += row["Revenue paise"]
            units += int(row["Quantity"])
        print(f"Units: {units}; revenue: INR {sum(totals.values()) // 100}.{sum(totals.values()) % 100:02d}")
        for product, paise in totals.items():
            print(f"  {product}: INR {paise // 100}.{paise % 100:02d}")
        if (
            result.input_count,
            result.accepted_count,
            result.excluded_count,
            units,
            sum(totals.values()),
        ) != (6, 4, 2, 10, 430000):
            raise RuntimeError("Stage C sales demo verification failed.")
    else:
        print("Accepted IDs:", ", ".join(row["Student ID"] for row in result.clean.records()))
        if (result.input_count, result.accepted_count, result.excluded_count) != (5, 3, 2):
            raise RuntimeError("Stage C attendance demo verification failed.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Stage C sample pipeline verification")
    parser.add_argument("--dataset", choices=("sales", "attendance", "both"), default="both")
    args = parser.parse_args(argv)
    for domain in ("sales", "attendance") if args.dataset == "both" else (args.dataset,):
        demo(domain)
    print("\nStage C sample checks passed. Original source files were not modified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
