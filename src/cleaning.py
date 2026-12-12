"""
Cleans a table the same way at training time and at prediction time, and records every change.

``fit`` looks at an upload and writes a recipe (plain JSON, saved with the model). ``apply`` replays that recipe.
Two rules hold throughout: a missing result is never filled in, and nothing is changed without appearing in the report.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

# "none" is deliberately absent: in lending data it often is a real answer ("Collateral: None").
BLANKS = {"", "na", "n/a", "n.a.", "nan", "null", "nil", "-", "--", "?", "#n/a", "#value!", "#div/0!", "#ref!"}
TYPE_SHARE = 0.9  # a column is numbers (or dates) when at least this share of its filled values reads as one
DATE_PARTS = ("year", "month", "day", "dow")

_CURRENCY = r"(?:₹|rs\.?|inr|usd|\$|€|£)"
_PREFIX = re.compile(rf"^{_CURRENCY}\s*", re.I)
_SUFFIX = re.compile(rf"\s*(?:/-|{_CURRENCY}|%)$", re.I)
_SCALE = re.compile(r"\s*(lakhs?|lacs?|crores?)$", re.I)
_GROUPED = re.compile(r"\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?")  # both 1,234,567 and 12,34,567
_PLAIN = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_ISO = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T].*)?")
_DMY = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?:[ T].*)?")
_D_MON_Y = re.compile(r"(\d{1,2})[ -]([A-Za-z]{3,9})[ ,-]+(\d{4}|\d{2})(?:[ T].*)?")
_MON_D_Y = re.compile(r"([A-Za-z]{3,9})[ -](\d{1,2})[ ,-]+(\d{4})(?:[ T].*)?")
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


class CleaningError(ValueError):
    """A value at prediction time that cannot be read the way the model was trained."""


def _text(v: Any) -> Optional[str]:
    """The trimmed text of a cell, or None when it is blank."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NA:
        return None
    if isinstance(v, (np.floating, float)) and float(v).is_integer():
        v = int(v)
    s = " ".join(str(v).split())
    return None if s.casefold() in BLANKS else s


def parse_number(s: str) -> Optional[float]:
    t = s.strip()
    negative = t.startswith("(") and t.endswith(")")  # accounting style
    if negative:
        t = t[1:-1].strip()
    if t and t[0] in "+-":
        negative, t = negative != (t[0] == "-"), t[1:].strip()
    t = _PREFIX.sub("", t)
    if t[:1] == "-":
        negative, t = not negative, t[1:].strip()
    t = _SUFFIX.sub("", t)
    scale = 1.0
    found = _SCALE.search(t)
    if found:
        scale = 1e7 if found.group(1).lower().startswith("c") else 1e5
        t = t[:found.start()]
    t = _SUFFIX.sub("", t).strip()
    if "," in t:
        if not _GROUPED.fullmatch(t):
            return None
        t = t.replace(",", "")
    if not _PLAIN.fullmatch(t):
        return None
    n = float(t) * scale
    if not math.isfinite(n):
        return None
    return -n if negative else n


def _date(y: int, m: int, d: int) -> Optional[dt.date]:
    if y < 100:
        y += 2000 if y < 70 else 1900
    try:
        return dt.date(y, m, d) if 1900 <= y <= 2200 else None
    except ValueError:
        return None


def parse_date(s: str, day_first: bool = True) -> Optional[dt.date]:
    m = _ISO.fullmatch(s)
    if m:
        return _date(int(m[1]), int(m[2]), int(m[3]))
    m = _DMY.fullmatch(s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        first_is_day = True if a > 12 else False if b > 12 else day_first
        return _date(y, b, a) if first_is_day else _date(y, a, b)
    m = _D_MON_Y.fullmatch(s)
    if m and m[2][:3].lower() in _MONTHS:
        return _date(int(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]))
    m = _MON_D_Y.fullmatch(s)
    if m and m[1][:3].lower() in _MONTHS:
        return _date(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))
    return None


def _day_order(values: List[str]) -> Tuple[bool, bool]:
    """(day comes first, whether that had to be assumed)."""
    day_first = month_first = 0
    for s in values:
        m = _DMY.fullmatch(s)
        if m:
            a, b = int(m[1]), int(m[2])
            day_first += a > 12 >= b
            month_first += b > 12 >= a
    ambiguous_only = day_first == 0 and month_first == 0 and any(_DMY.fullmatch(s) for s in values)
    return month_first <= day_first, ambiguous_only


def _entry(column: str, change: str, count: int, examples: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"column": column, "change": change, "count": int(count), "examples": (examples or [])[:3]}


def _spelling_map(values: List[str]) -> Dict[str, str]:
    """casefolded value -> the spelling to use for it (the most common one in the upload)."""
    seen: Dict[str, Counter] = {}
    for s in values:
        seen.setdefault(s.casefold(), Counter())[s] += 1
    mapping = {k: c.most_common(1)[0][0] for k, c in seen.items()}
    if set(mapping) <= {"y", "yes", "n", "no"} and set(mapping) & {"y", "n"}:
        mapping = {"y": "Yes", "yes": "Yes", "n": "No", "no": "No"}
    return mapping


def _fit_column(name: str, series: pd.Series, report: List[Dict[str, Any]]) -> Dict[str, Any]:
    raw = [None if v is None or v is pd.NA or (isinstance(v, float) and math.isnan(v)) else str(v) for v in series]
    values = [_text(v) for v in series]
    markers = [r.strip() for r, v in zip(raw, values) if v is None and r is not None and r.strip()]
    if markers:
        report.append(_entry(name, "Blank markers treated as empty", len(markers), sorted(set(markers))))
    filled = [v for v in values if v is not None]
    if not filled:
        return {"kind": "text", "map": {}}

    # Codes such as 007 or 00412 keep their zeros.
    coded = any(re.fullmatch(r"0\d+", v) for v in filled)
    if not coded:
        parsed = {v: parse_number(v) for v in set(filled)}
        unread = [v for v in filled if parsed[v] is None]
        if len(unread) <= (1 - TYPE_SHARE) * len(filled):
            rewritten = [v for v in filled if parsed[v] is not None and not _PLAIN.fullmatch(v.lstrip("+-"))]
            if rewritten:
                report.append(_entry(name, "Read as numbers (removed currency signs, commas or units)",
                                     len(rewritten), [f"{v} → {parsed[v]:g}" for v in dict.fromkeys(rewritten)]))
            if unread:
                report.append(_entry(name, "Not a number, left empty", len(unread), list(dict.fromkeys(unread))))
            return {"kind": "number"}

        day_first, assumed = _day_order(filled)
        dates = {v: parse_date(v, day_first) for v in set(filled)}
        unread = [v for v in filled if dates[v] is None]
        if len(unread) <= (1 - TYPE_SHARE) * len(filled):
            if any(_DMY.fullmatch(v) for v in filled):
                order = "day/month/year" if day_first else "month/day/year"
                why = (f"Read as {order}. ASSUMED: every date also works the other way round" if assumed
                       else f"Read as {order}")
            else:
                why = "Read as dates"
            report.append(_entry(name, why, len(filled) - len(unread),
                                 [f"{v} → {dates[v].isoformat()}" for v in dict.fromkeys(filled) if dates[v]]))
            if unread:
                report.append(_entry(name, "Not a date, left empty", len(unread), list(dict.fromkeys(unread))))
            return {"kind": "date", "day_first": day_first}

    mapping = _spelling_map(filled)
    changed = [(r, mapping[v.casefold()]) for r, v in zip(raw, values)
               if v is not None and r != mapping[v.casefold()]]
    if changed:
        report.append(_entry(name, "Spacing, capitals or yes/no spellings made consistent", len(changed),
                             [f"{a!r} → {b!r}" for a, b in dict.fromkeys(changed)]))
    return {"kind": "text", "map": mapping}


def _apply_column(name: str, series: pd.Series, spec: Dict[str, Any], strict: bool) -> pd.Series:
    out: List[Any] = []
    for v in series:
        s = _text(v)
        if s is None:
            out.append(None)
            continue
        if spec["kind"] == "number":
            value = parse_number(s)
        elif spec["kind"] == "date":
            d = parse_date(s, spec.get("day_first", True))
            value = d.isoformat() if d else None
        else:
            value = spec.get("map", {}).get(s.casefold(), s)
        if value is None and strict:
            raise CleaningError(f"'{s}' in '{name}' is not a readable {spec['kind']}.")
        out.append(value)

    if spec["kind"] == "number":
        nums = pd.Series([np.nan if v is None else v for v in out], index=series.index, dtype="float64")
        if len(nums) and nums.notna().all() and (nums == nums.round()).all() and nums.abs().max() < 2 ** 53:
            return nums.astype("int64")
        return nums
    # object dtype on every pandas version, so later type checks behave the same everywhere
    return pd.Series([np.nan if v is None else v for v in out], index=series.index, dtype=object)


def fit(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Any], List[Dict[str, Any]]]:
    """Returns (cleaned table, recipe, report). Column names and row order are kept."""
    report: List[Dict[str, Any]] = []
    columns = {str(c): _fit_column(str(c), df[c], report) for c in df.columns}
    recipe = {"version": 1, "columns": columns}
    return apply(df, recipe), recipe, report


def apply(df: pd.DataFrame, recipe: Optional[Dict[str, Any]], strict: bool = False) -> pd.DataFrame:
    """Replays the recipe. Columns the recipe does not know are passed through untouched."""
    if not recipe:
        return df
    specs = recipe["columns"]
    return pd.DataFrame(
        {c: _apply_column(str(c), df[c], specs[str(c)], strict) if str(c) in specs else df[c] for c in df.columns},
        index=df.index)


def expand_dates(df: pd.DataFrame, recipe: Optional[Dict[str, Any]]) -> pd.DataFrame:
    """Turns each date column into numbers a model can use."""
    if not recipe:
        return df
    df = df.copy()
    for name, spec in recipe["columns"].items():
        if spec["kind"] != "date" or name not in df.columns:
            continue
        dates = [None if not isinstance(v, str) else dt.date.fromisoformat(v) for v in df[name]]
        for part in DATE_PARTS:
            df[f"{name}_{part}"] = pd.Series(
                [np.nan if d is None else (d.weekday() if part == "dow" else getattr(d, part)) for d in dates],
                index=df.index, dtype="float64")
        df = df.drop(columns=[name])
    return df


def prepare(df: pd.DataFrame, recipe: Optional[Dict[str, Any]], strict: bool = False) -> pd.DataFrame:
    """Raw prediction input -> the columns the model was trained on. Models saved before cleaning pass through."""
    return expand_dates(apply(df, recipe, strict=strict), recipe)
