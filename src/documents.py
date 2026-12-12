"""
Reads a table out of a PDF or a photo/scan.

Digital PDFs are read directly. Scanned pages and images go through a small OCR model (PP-OCRv4 mobile, shipped
inside rapidocr-onnxruntime, so nothing is downloaded at run time). Reading a document is never exact, so the result
is always returned for the user to check, with the doubtful cells marked.
"""
from __future__ import annotations

import io
import math
import re
import statistics
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from src.cleaning import parse_date, parse_number
from src.ingest import MAX_COLUMNS, MAX_ROWS, IngestError, column_names

IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")
DOCUMENT_TYPES = (".pdf",) + IMAGE_TYPES
MAX_TEXT_PAGES = 100
MAX_OCR_PAGES = 10
MAX_IMAGE_PIXELS = 40_000_000
MAX_SIDE = 3000
OCR_DPI = 200
LOW_CONFIDENCE = 0.90

_PAGE_NUMBER = re.compile(r"(?i)^(page\s*)?\d+(\s*(of|/)\s*\d+)?$")
_ocr_engine = None
_ocr_lock = threading.Lock()  # one OCR job at a time keeps the server responsive


class PasswordRequired(IngestError):
    """The PDF is encrypted and no (or a wrong) password was given."""


@dataclass
class Word:
    x0: float
    x1: float
    top: float
    bottom: float
    text: str
    confidence: float = 1.0


Cell = Tuple[str, float]  # text, lowest confidence of the words in it


@dataclass
class Document:
    table: pd.DataFrame
    notes: List[str]
    flags: List[dict]  # {"row": int, "column": str, "reason": str}


# ── layout ──────────────────────────────────────────────────────────────────

def _lines(words: List[Word]) -> List[List[Word]]:
    if not words:
        return []
    height = statistics.median(w.bottom - w.top for w in words)
    lines: List[List[Word]] = []
    centre = None
    for w in sorted(words, key=lambda w: ((w.top + w.bottom) / 2, w.x0)):
        c = (w.top + w.bottom) / 2
        if centre is None or c - centre > 0.6 * height:
            lines.append([])
            centre = c
        lines[-1].append(w)
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _join(left: str, right: str) -> str:
    """Joins two pieces of one cell. OCR can split a date and read the separator in both halves."""
    if left and right and left[-1] in "/-." and right[0] == left[-1] and left[-2:-1].isdigit() and right[1:2].isdigit():
        return left + right[1:]
    return f"{left} {right}".strip()


def _cells(line: List[Word]) -> List[Tuple[float, float, str, float]]:
    """Joins words separated by less than about a character height into one cell."""
    out: List[List] = []
    for w in line:
        height = w.bottom - w.top
        if out and w.x0 - out[-1][1] < 0.8 * height:
            out[-1][1] = max(out[-1][1], w.x1)
            out[-1][2] = _join(out[-1][2], w.text)
            out[-1][3] = min(out[-1][3], w.confidence)
        else:
            out.append([w.x0, w.x1, w.text, w.confidence])
    return [tuple(c) for c in out]


def table_from_words(pages: List[List[Word]]) -> Tuple[List[List[Cell]], int]:
    """(rows of cells with the heading row first, number of lines above the table) from positioned words."""
    lines = [_cells(line) for page in pages for line in _lines(page)]
    multi = [len(c) for c in lines if len(c) >= 2]
    if not multi:
        return [], 0
    typical = Counter(multi).most_common(1)[0][0]
    start = next(i for i, c in enumerate(lines) if len(c) >= typical)

    # Columns are where the cells of the well-formed lines sit.
    spans = sorted((x0, x1) for c in lines[start:] if len(c) == typical for x0, x1, _, _ in c)
    columns: List[List[float]] = []
    for x0, x1 in spans:
        if columns and x0 <= columns[-1][1]:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    if len(columns) < typical:  # a long value bridged two columns: fall back to the heading line
        columns = [[x0, x1] for x0, x1, _, _ in lines[start]]
    if len(columns) > MAX_COLUMNS:
        raise IngestError("The layout is too complex to read as a table.")

    def place(x0: float, x1: float) -> int:
        overlap = [min(x1, b) - max(x0, a) for a, b in columns]
        best = max(range(len(columns)), key=overlap.__getitem__)
        if overlap[best] > 0:
            return best
        mid = (x0 + x1) / 2
        return min(range(len(columns)), key=lambda i: abs(mid - sum(columns[i]) / 2))

    rows: List[List[Cell]] = []
    for cells in lines[start:]:
        row: List[Cell] = [("", 1.0)] * len(columns)
        for x0, x1, text, conf in cells:
            i = place(x0, x1)
            old, old_conf = row[i]
            row[i] = (_join(old, text), min(old_conf, conf))
        filled = [i for i, (t, _) in enumerate(row) if t]
        if len(cells) == 1 and _PAGE_NUMBER.match(cells[0][2]):
            continue
        if rows and [t for t, _ in row] == [t for t, _ in rows[0]]:
            continue  # the heading repeated on a later page
        # A lone piece of text under an earlier row is that row's text wrapping onto a second line.
        if len(rows) > 1 and len(filled) == 1 and filled[0] != 0 and parse_number(row[filled[0]][0]) is None:
            i = filled[0]
            old, old_conf = rows[-1][i]
            if old and parse_number(old) is None:
                rows[-1][i] = (f"{old} {row[i][0]}", min(old_conf, row[i][1]))
                continue
        rows.append(row)
    return rows, start


# ── checks on what was read ──────────────────────────────────────────────────

def _money(text: str) -> Optional[float]:
    """A statement amount, allowing a trailing Cr/Dr as banks print it."""
    m = re.fullmatch(r"(?i)\s*(.*?)\s*(cr|dr)\.?\s*", text)
    if m:
        n = parse_number(m.group(1))
        return None if n is None else (-n if m.group(2).lower() == "dr" else n)
    return parse_number(text)


def balance_check(df: pd.DataFrame) -> Tuple[List[dict], Optional[str]]:
    """For bank statements: each balance must equal the previous one plus credit minus debit."""
    def find(pattern):
        return next((c for c in df.columns if re.search(pattern, c, re.I)), None)

    balance = find(r"balance")
    debit = find(r"debit|withdraw|\bdr\b")
    credit = next((c for c in df.columns if c != debit and re.search(r"credit|deposit|\bcr\b", c, re.I)), None)
    if not (balance and debit and credit) or len(df) < 2:
        return [], None

    values = [(_money(r[balance]), _money(r[debit]) or 0.0, _money(r[credit]) or 0.0) for _, r in df.iterrows()]

    def mismatches(order: List[int]) -> Tuple[List[int], int]:
        bad, checked = [], 0
        for prev, cur in zip(order, order[1:]):
            before, (after, out, into) = values[prev][0], values[cur]
            if before is None or after is None:
                continue
            checked += 1
            if abs(before - abs(out) + abs(into) - after) > 0.011:
                bad.append(cur)
        return bad, checked

    forward = list(range(len(df)))
    bad, checked = min((mismatches(forward), mismatches(forward[::-1])), key=lambda r: len(r[0]))  # newest-first too
    if not checked:
        return [], None
    flags = [{"row": i, "column": balance, "reason": "balance does not follow from the previous row"}
             for i in sorted(bad)]
    note = (f"Balance check: {checked - len(bad)} of {checked} rows add up."
            + (" Check the marked rows against your document." if bad else ""))
    return flags, note


def _finish(rows: List[List[Cell]], notes: List[str]) -> Document:
    rows = [r for r in rows if any(t.strip() for t, _ in r)]
    if len(rows) < 2:
        raise IngestError("No table was found. The page needs column headings with rows underneath.")
    header, body = rows[0], rows[1:]
    if len(body) > MAX_ROWS:
        raise IngestError(f"The document has too many rows; the limit is {MAX_ROWS:,}.")
    names = column_names([t for t, _ in header], notes)
    df = pd.DataFrame([[t for t, _ in r] for r in body], columns=names, dtype=object)

    flags = [{"row": i, "column": names[j], "reason": "hard to read"}
             for i, r in enumerate(body) for j, (t, conf) in enumerate(r) if t and conf < LOW_CONFIDENCE]
    seen = {(f["row"], f["column"]) for f in flags}
    for j, name in enumerate(names):  # a value unlike the rest of its column is usually a misread
        filled = [(i, r[j][0]) for i, r in enumerate(body) if r[j][0].strip()]
        for reason, reads in (("expected a number", _money), ("expected a date", parse_date)):
            odd = [i for i, t in filled if reads(t) is None]
            if filled and odd and len(odd) <= 0.2 * len(filled):
                flags += [{"row": i, "column": name, "reason": reason} for i in odd if (i, name) not in seen]
    balance_flags, note = balance_check(df)
    if note:
        notes.append(note)
    return Document(df, notes, flags + balance_flags)


# ── readers ──────────────────────────────────────────────────────────────────

def _engine():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


def straighten(boxes: list) -> list:
    """Rotates OCR boxes (four corner points each) so that text lines are level.

    Phone photos are rarely straight, and even a degree or two makes the two ends of a wide row look like
    different rows. The tilt is read from the top edges of the wider boxes, where it can be measured well.
    """
    angles = []
    for box in boxes:
        (x0, y0), (x1, y1) = box[0], box[1]
        height = math.dist(box[0], box[3])
        if x1 - x0 > 3 * height > 0:
            angles.append(math.atan2(y1 - y0, x1 - x0))
    if not angles:
        return boxes
    angle = statistics.median(angles)
    if abs(angle) < math.radians(0.15):
        return boxes
    cos, sin = math.cos(-angle), math.sin(-angle)
    return [[(x * cos - y * sin, x * sin + y * cos) for x, y in box] for box in boxes]


def ocr_words(image) -> List[Word]:
    """Runs OCR on a PIL image."""
    import numpy as np
    with _ocr_lock:
        result, _ = _engine()(np.asarray(image.convert("RGB"))[:, :, ::-1])  # the model expects BGR
    found = [(box, str(text).strip(), float(score)) for box, text, score in result or [] if str(text).strip()]
    words = []
    for box, (_, text, score) in zip(straighten([box for box, _, _ in found]), found):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        words.append(Word(min(xs), max(xs), min(ys), max(ys), text, score))
    return words


def _shrink(image):
    scale = MAX_SIDE / max(image.size)
    return image.resize((int(image.width * scale), int(image.height * scale))) if scale < 1 else image


def _read_image(raw: bytes) -> Document:
    from PIL import Image, ImageOps
    try:
        image = Image.open(io.BytesIO(raw))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise IngestError("This image is too large. Use one under 40 megapixels.")
        image = _shrink(ImageOps.exif_transpose(image))  # phone photos carry their rotation separately
    except IngestError:
        raise
    except Exception:
        raise IngestError("Could not open this image.")
    rows, skipped = table_from_words([ocr_words(image)])
    notes = ["Read from an image with OCR. Check the values before using them."]
    if skipped:
        notes.append(f"Skipped {skipped} line(s) above the table.")
    return _finish(rows, notes)


def _ruled_tables(pdf) -> List[List[List[str]]]:
    """Tables drawn with lines, joined across pages when they have the same columns."""
    rows: List[List[str]] = []
    for page in pdf.pages:
        for table in page.extract_tables():
            table = [[" ".join(str(c or "").split()) for c in r] for r in table]
            if len(table) < 2 or len(table[0]) < 2:
                continue
            if not rows:
                rows = table
            elif len(table[0]) == len(rows[0]):
                rows += table[1:] if table[0] == rows[0] else table
    return rows


def _read_pdf(raw: bytes, password: Optional[str]) -> Document:
    import pdfplumber
    try:
        pdf = pdfplumber.open(io.BytesIO(raw), password=password or "")
        pages = len(pdf.pages)
    except Exception as e:
        causes = f"{type(e).__name__} {e!r} {e.__cause__!r} {e.__context__!r}"
        if "Password" in causes or "Encrypt" in causes:
            raise PasswordRequired("This PDF is password protected. Enter its password."
                                   if not password else "That password did not open the PDF.")
        raise IngestError("Could not open this PDF. It may be damaged.")
    with pdf:
        if pages > MAX_TEXT_PAGES:
            raise IngestError(f"This PDF has {pages} pages; the limit is {MAX_TEXT_PAGES}.")
        scanned = [i for i, p in enumerate(pdf.pages) if len(p.chars) < 20]
        if not scanned:
            ruled = _ruled_tables(pdf)
            if ruled:
                return _finish([[(c, 1.0) for c in r] for r in ruled], ["Read the tables drawn in the PDF."])
        if len(scanned) > MAX_OCR_PAGES:
            raise IngestError(f"This PDF has {len(scanned)} scanned pages; the limit is {MAX_OCR_PAGES}.")

        words_by_page: List[List[Word]] = []
        for i, page in enumerate(pdf.pages):
            if i in scanned:
                image = _shrink(page.to_image(resolution=OCR_DPI).original)
                words_by_page.append(ocr_words(image))
            else:
                words_by_page.append([Word(w["x0"], w["x1"], w["top"], w["bottom"], w["text"])
                                      for w in page.extract_words()])
    rows, skipped = table_from_words(words_by_page)
    notes = ([f"Read {len(scanned)} scanned page(s) with OCR. Check the values before using them."] if scanned
             else ["Read the PDF's text and rebuilt the columns from their positions."])
    if skipped:
        notes.append(f"Skipped {skipped} line(s) above the table.")
    return _finish(rows, notes)


def read_document(raw: bytes, filename: str, password: Optional[str] = None) -> Document:
    if not raw:
        raise IngestError("The file is empty.")
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf":
        return _read_pdf(raw, password)
    if suffix in IMAGE_TYPES:
        return _read_image(raw)
    raise IngestError("This file type is not supported.")
