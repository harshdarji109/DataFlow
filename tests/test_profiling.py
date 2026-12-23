"""Verify exact full-scan statistics and advisory type settings."""

from pathlib import Path

from dataflow.engine.profiling import profile_dataset

SAMPLES = Path(__file__).parents[1] / "samples"


def test_sales_full_profile():
    result = profile_dataset(SAMPLES / "sales.csv")
    assert (result.row_count, result.column_count, result.duplicate_rows) == (6, 4, 1)
    assert result.duplicate_examples[0].row == 2
    columns = {column.name: column for column in result.columns}
    assert columns["Order ID"].distinct == 5
    assert columns["Product"].spelling_groups == 2
    assert columns["Quantity"].suggested_type == "Integer"
    assert columns["Quantity"].invalid == 0  # negative is a valid integer, not a cleaning rule


def test_attendance_missing_invalid_and_ids():
    result = profile_dataset(SAMPLES / "attendance.csv")
    columns = {column.name: column for column in result.columns}
    assert result.row_count == 5
    assert columns["Student ID"].suggested_type == "Text"
    assert columns["Student ID"].distinct == 3
    assert columns["Date"].suggested_type == "Date"
    assert columns["Date"].invalid == 1
    assert columns["Status"].missing == 1
    assert columns["Status"].spelling_groups == 1


def test_full_scan_beyond_preview_override_and_zero(tmp_path):
    path = tmp_path / "large.csv"
    path.write_text("ID,Amount\n" + "001,0\n" * 105 + "002,wrong\n003,\n", encoding="utf-8")
    result = profile_dataset(path, overrides={"Amount": {"type": "Integer"}})
    assert result.row_count == 107 and result.duplicate_rows == 104
    assert result.columns[1].invalid == 1 and result.columns[1].missing == 1
    assert result.columns[1].distinct == 2
    assert any(example.row == 106 for example in result.columns[1].examples)


def test_ambiguous_dates_require_format(tmp_path):
    path = tmp_path / "dates.csv"
    path.write_text("Date\n01/02/2026\n15/02/2026\n", encoding="utf-8")
    result = profile_dataset(path)
    assert result.columns[0].ambiguous_dates == result.columns[0].invalid == 1
    fixed = profile_dataset(path, overrides={"Date": {"type": "Date", "date_format": "%d/%m/%Y"}})
    assert fixed.columns[0].invalid == 0


def test_header_only_profile(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("ID,Amount\n", encoding="utf-8")
    result = profile_dataset(path)
    assert result.row_count == 0 and result.columns[0].suggested_type == "Text"


def test_numeric_mixed_whole_and_fractional_values(tmp_path):
    path = tmp_path / "numbers.csv"
    path.write_text("Amount\n1\n2\n3\n4\n5.5\n", encoding="utf-8")
    result = profile_dataset(path)
    assert result.columns[0].suggested_type == "Decimal"
    assert result.columns[0].invalid == 0
