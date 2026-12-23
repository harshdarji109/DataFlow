"""Configurable CSV/XLSX extraction and source preservation."""

from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from dataflow.engine.excel_reader import list_sheets
from dataflow.engine.readers import ReaderError, ReadOptions, open_dataset, preview_dataset


def test_csv_sales_preview():
    path = Path(__file__).parents[1] / "samples" / "sales.csv"
    original = path.read_bytes()
    data = preview_dataset(path)
    assert data.columns == ("Order ID", "Product", "Quantity", "Unit price")
    assert len(data.rows) == 6
    assert data.rows[0] == data.rows[1] == ("O101", "Mouse", "2", "500")
    assert path.read_bytes() == original


def test_csv_options_quotes_header_and_ids(tmp_path):
    path = tmp_path / "ids.csv"
    path.write_bytes('Report\nID;Name\n001;"Café; Ltd"\n002;"line\nbreak"\n'.encode("cp1252"))
    data = preview_dataset(path, ReadOptions(encoding="cp1252", delimiter=";", header_row=2))
    assert data.rows == (("001", "Café; Ltd"), ("002", "line\nbreak"))
    with pytest.raises(ReaderError, match="encoding"):
        preview_dataset(path, ReadOptions(delimiter=";", header_row=2))


def test_csv_no_header_and_bounded_preview(tmp_path):
    path = tmp_path / "long.csv"
    path.write_text("001,0\n" * 150, encoding="utf-8")
    options = ReadOptions(header_row=0)
    sample = preview_dataset(path, options)
    assert sample.columns == ("Column 1", "Column 2")
    assert len(sample.rows) == 100 and sample.truncated
    with open_dataset(path, options) as (_, rows):
        assert len(list(rows)) == 150


@pytest.mark.parametrize("content", ["", "a,a\n1,2", "a,b\n1", 'a,b\n1,"unfinished'])
def test_invalid_csv(tmp_path, content):
    path = tmp_path / "bad.csv"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ReaderError):
        preview_dataset(path)


def test_xlsx_sheets_options_and_ids(tmp_path):
    path = tmp_path / "demo.xlsx"
    workbook = Workbook()
    workbook.active.title = "Summary"
    workbook.active.append(["Count"])
    workbook.active.append([2])
    sheet = workbook.create_sheet("Attendance")
    sheet.append(["Report"])
    sheet.append(["Student ID", "Date", "Status"])
    sheet.append(["001", date(2026, 12, 1), "Present"])
    sheet.append([2, date(2026, 12, 1), None])
    sheet["A4"].number_format = "000"
    workbook.save(path)
    workbook.close()
    original = path.read_bytes()
    assert list_sheets(path) == ("Summary", "Attendance")
    data = preview_dataset(path, ReadOptions(sheet="Attendance", header_row=2))
    assert data.rows == (("001", "2026-12-01", "Present"), ("002", "2026-12-01", ""))
    assert path.read_bytes() == original
    with pytest.raises(ReaderError, match="not found"):
        preview_dataset(path, ReadOptions(sheet="Missing"))


def test_corrupt_excel_and_missing_source(tmp_path):
    path = tmp_path / "broken.xlsx"
    path.write_bytes(b"broken")
    with pytest.raises(ReaderError, match="Excel workbook"):
        list_sheets(path)
    with pytest.raises(ReaderError, match="missing"):
        preview_dataset(tmp_path / "missing.csv")
