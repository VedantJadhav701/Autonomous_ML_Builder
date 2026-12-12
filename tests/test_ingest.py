"""Every accepted file type must come out as the same table, and nothing may vanish silently."""
import datetime as dt
import io
import json

import pytest
from openpyxl import Workbook

from src import ingest

EXPECTED = [["Asha", "120000"], ["Ravi", "90000"]]


def _rows(raw, name):
    df, notes = ingest.read_table(raw, name)
    return list(df.columns), df.values.tolist(), notes


@pytest.mark.parametrize("raw,name", [
    (b"name,income\nAsha,120000\nRavi,90000\n", "a.csv"),
    (b"name;income\nAsha;120000\nRavi;90000\n", "a.csv"),
    (b"name\tincome\nAsha\t120000\nRavi\t90000\n", "a.tsv"),
    (b"name|income\r\nAsha|120000\r\nRavi|90000\r\n", "a.txt"),
    ("name,income\nAsha,120000\nRavi,90000\n".encode("utf-16"), "a.csv"),
    (b"\xef\xbb\xbfname,income\nAsha,120000\nRavi,90000\n", "A.CSV"),
    (json.dumps([{"name": "Asha", "income": 120000}, {"name": "Ravi", "income": 90000}]).encode(), "a.json"),
    (json.dumps({"data": [{"name": "Asha", "income": 120000}, {"name": "Ravi", "income": 90000}]}).encode(), "a.json"),
    (b'{"name":"Asha","income":120000}\n{"name":"Ravi","income":90000}\n', "a.jsonl"),
])
def test_same_table_from_every_format(raw, name):
    assert _rows(raw, name)[:2] == (["name", "income"], EXPECTED)


def test_quoted_commas_title_lines_and_headings():
    raw = b'Loan report 2024\n\n"name","income",,name\n"Asha","1,20,000",x,a\n"Ravi","90,000",y,b\n'
    columns, rows, notes = _rows(raw, "a.csv")
    assert columns == ["name", "income", "column_3", "name_2"] and rows[0][1] == "1,20,000"
    assert any("above the column headings" in n for n in notes) and any("column_3" in n for n in notes)


def test_excel_picks_the_fullest_sheet_and_keeps_dates_and_whole_numbers():
    wb = Workbook()
    wb.active.title = "Cover"
    wb.active.append(["Prepared by finance"])
    data = wb.create_sheet("Loans")
    data.append(["Monthly loans"])
    data.append(["name", "amount", "date", "rate"])
    data.append(["Asha", 120000.0, dt.datetime(2024, 3, 5), 11.5])
    data.append(["Ravi", 90000, dt.date(2024, 4, 1), None])
    buf = io.BytesIO()
    wb.save(buf)
    columns, rows, notes = _rows(buf.getvalue(), "book.xlsx")
    assert columns == ["name", "amount", "date", "rate"]
    assert rows == [["Asha", "120000", "2024-03-05", "11.5"], ["Ravi", "90000", "2024-04-01", ""]]
    assert any("'Loans'" in n and "Cover" in n for n in notes)


@pytest.mark.parametrize("raw,name", [
    (b"", "a.csv"), (b"a,b\n", "a.csv"), (b"a,b\n1,2,3\n4,5\n6,7\n", "a.csv"), (b"not a zip", "a.xlsx"),
    (b"not a workbook", "a.xls"), (b"{", "a.json"), (b"[1,2]", "a.json"), (b"MZ\x00\x00", "a.csv"),
    (b"a,b\n1,2\n", "a.docx"),
])
def test_unreadable_files_give_a_clear_error(raw, name):
    with pytest.raises(ingest.IngestError):
        ingest.read_table(raw, name)
