"""
Turns an uploaded file (CSV/TSV, Excel, JSON) into one table of text cells.

Types are not guessed here; src/cleaning.py does that, so every file format is treated identically. Anything this
module skips or renames is returned as a note for the user. Rows are never dropped silently.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, List, Tuple

import pandas as pd

MAX_ROWS = 200_000
MAX_COLUMNS = 500
MAX_EXCEL_UNPACKED_BYTES = 100 * 1024 * 1024  # an .xlsx is a zip; refuse one that expands absurdly
TEXT_TYPES = (".csv", ".tsv", ".txt")
EXCEL_TYPES = (".xlsx", ".xlsm", ".xls")
JSON_TYPES = (".json", ".jsonl", ".ndjson")
ACCEPTED = TEXT_TYPES + EXCEL_TYPES + JSON_TYPES


class IngestError(ValueError):
    """The file cannot be read; the message is shown to the user."""


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time() else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float):
        if v != v:
            return ""
        return str(int(v)) if v.is_integer() and abs(v) < 2 ** 53 else repr(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _filled(row: List[str]) -> int:
    return sum(1 for c in row if c.strip())


def _trim(row: List[str]) -> List[str]:
    while row and not row[-1].strip():
        row = row[:-1]
    return row


def column_names(header: List[str], notes: List[str]) -> List[str]:
    """Trimmed, non-empty, unique column names; every renaming is noted."""
    names: List[str] = []
    for i, raw in enumerate(header, start=1):
        name = " ".join(raw.split())
        if not name:
            name = f"column_{i}"
            notes.append(f"Column {i} had no heading and was named '{name}'.")
        base, n = name, 2
        while name in names:
            name, n = f"{base}_{n}", n + 1
        if name != base:
            notes.append(f"Two columns were called '{base}'; the second is now '{name}'.")
        names.append(name)
    return names


def _to_table(rows: List[List[str]], notes: List[str]) -> pd.DataFrame:
    """Finds the heading row, names the columns and checks that every data row fits."""
    rows = [_trim(r) for r in rows]
    rows = [r for r in rows if r]
    if not rows:
        raise IngestError("The file has no data.")
    # The table's width is the most common row length; title lines above it are much narrower.
    width = Counter(len(r) for r in rows[:200]).most_common(1)[0][0]
    head = next((i for i, r in enumerate(rows[:30]) if len(r) >= width and _filled(r) >= max(1, width // 2)), 0)
    if head:
        notes.append(f"Skipped {head} line(s) above the column headings.")
    header, body = rows[head], rows[head + 1:]
    width = len(header)
    if width > MAX_COLUMNS:
        raise IngestError(f"The file has {width} columns; the limit is {MAX_COLUMNS}.")
    if len(body) > MAX_ROWS:
        raise IngestError(f"The file has {len(body):,} rows; the limit is {MAX_ROWS:,}.")

    names = column_names(header, notes)

    for i, r in enumerate(body, start=head + 2):
        if len(r) > width:
            raise IngestError(f"Line {i} has {len(r)} values but there are only {width} column headings.")
    return pd.DataFrame([r + [""] * (width - len(r)) for r in body], columns=names, dtype=object)


def _decode(raw: bytes, notes: List[str]) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        notes.append("The file is not UTF-8; it was read as Windows text. Check any accented or Indian-script names.")
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError:
            return raw.decode("latin-1")


def _delimiter(text: str) -> str:
    lines = [ln for ln in text.splitlines()[:60] if ln.strip()]
    best, best_score = ",", (0, 0)
    for d in (",", ";", "\t", "|"):
        widths = Counter(len(r) for r in csv.reader(lines, delimiter=d))
        width, hits = max(((w, h) for w, h in widths.items() if w > 1), key=lambda wh: wh[1], default=(1, 0))
        if (hits, width) > best_score:
            best, best_score = d, (hits, width)
    return best


def _read_text(raw: bytes, notes: List[str]) -> pd.DataFrame:
    text = _decode(raw, notes)
    if "\x00" in text:
        raise IngestError("This does not look like a text file.")
    delimiter = _delimiter(text)
    if delimiter != ",":
        notes.append(f"Columns are separated by {'tabs' if delimiter == chr(9) else repr(delimiter)}.")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error as e:
        raise IngestError(f"Could not read the file: {e}")
    return _to_table(rows, notes)


def _read_excel(raw: bytes, suffix: str, notes: List[str]) -> pd.DataFrame:
    sheets = []  # (name, rows)
    try:
        if suffix == ".xls":
            import xlrd
            book = xlrd.open_workbook(file_contents=raw)
            for sh in book.sheets():
                rows = []
                for r in range(min(sh.nrows, MAX_ROWS + 100)):
                    rows.append([_cell(xlrd.xldate_as_datetime(c.value, book.datemode)
                                       if c.ctype == xlrd.XL_CELL_DATE else c.value) for c in sh.row(r)])
                sheets.append((sh.name, rows))
        else:
            from openpyxl import load_workbook
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_EXCEL_UNPACKED_BYTES:
                    raise IngestError("This workbook expands to more than 100 MB. Export the sheet you need as CSV.")
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            for ws in book.worksheets:
                rows = []
                for row in ws.iter_rows(values_only=True):
                    rows.append([_cell(v) for v in row])
                    if len(rows) > MAX_ROWS + 100:
                        break
                sheets.append((ws.title, rows))
            book.close()
    except IngestError:
        raise
    except Exception:
        raise IngestError("Could not open this Excel file. It may be damaged or password protected.")

    sizes = [(sum(_filled(r) for r in rows), name, rows) for name, rows in sheets]
    best = max(sizes, key=lambda s: s[0], default=(0, "", []))
    if not best[0]:
        raise IngestError("The workbook is empty. If it uses formulas, open and save it in Excel first.")
    if len([s for s in sizes if s[0]]) > 1:
        others = ", ".join(name for n, name, _ in sizes if n and name != best[1])
        notes.append(f"Used the sheet '{best[1]}' (the one with the most data). Not used: {others}.")
    return _to_table(best[2], notes)


def _read_json(raw: bytes, notes: List[str]) -> pd.DataFrame:
    text = _decode(raw, notes)
    try:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = [json.loads(line) for line in text.splitlines() if line.strip()]
    except (json.JSONDecodeError, RecursionError):
        raise IngestError("Could not read this JSON file.")
    if isinstance(data, dict):
        lists = {k: v for k, v in data.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)}
        if lists:
            key = max(lists, key=lambda k: len(lists[k]))
            notes.append(f"Used the list '{key}' from the JSON file.")
            data = lists[key]
    if not isinstance(data, list) or not data or not all(isinstance(x, dict) for x in data):
        raise IngestError("The JSON must be a list of records, such as [{\"name\": ..., \"amount\": ...}, ...].")
    if len(data) > MAX_ROWS:
        raise IngestError(f"The file has {len(data):,} records; the limit is {MAX_ROWS:,}.")
    flat = pd.json_normalize(data, sep=".")
    if flat.shape[1] > MAX_COLUMNS:
        raise IngestError(f"The file has {flat.shape[1]} columns; the limit is {MAX_COLUMNS}.")
    rows = [[str(c) for c in flat.columns]]
    # Take values from the object array so whole numbers are not turned into floats by a column with gaps.
    for record in flat.astype(object).itertuples(index=False, name=None):
        rows.append([_cell(v) for v in record])
    header, body = rows[0], rows[1:]
    return pd.DataFrame(body, columns=header, dtype=object)


def read_table(raw: bytes, filename: str) -> Tuple[pd.DataFrame, List[str]]:
    """Returns (table of text cells, notes). Raises IngestError with a message for the user."""
    if not raw.strip():
        raise IngestError("The file is empty.")
    suffix = Path(filename or "").suffix.lower()
    notes: List[str] = []
    if suffix in TEXT_TYPES:
        df = _read_text(raw, notes)
    elif suffix in EXCEL_TYPES:
        df = _read_excel(raw, suffix, notes)
    elif suffix in JSON_TYPES:
        df = _read_json(raw, notes)
    else:
        raise IngestError(f"This file type is not supported. Use one of: {', '.join(ACCEPTED)}.")
    if df.shape[1] == 0 or df.shape[0] == 0:
        raise IngestError("The file has column headings but no rows of data.")
    return df, notes


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")
