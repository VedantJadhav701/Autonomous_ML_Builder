"""
Data health check: finds the problems that make a model look great in the demo and fail in production.

Run on the raw upload before training. Every finding has a severity, a plain-language explanation
and, where it makes sense, a concrete fix the user can apply with one click (exclude columns).

Checks
- target leakage: a single column that predicts the target almost perfectly on its own (out-of-fold),
  or whose name embeds the target's name. These are columns that would not exist at decision time.
- unusable target: missing values, a single class, too few examples of a class.
- sample size, class imbalance.
- columns that are empty, constant, mostly missing, or look like row identifiers.
- duplicate rows, and identical rows with different outcomes.

Everything is deterministic (fixed seeds) so the same file always gets the same report.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

SEED = 42
MAX_ROWS_FOR_LEAKAGE = 5000
MAX_COLUMNS_FOR_LEAKAGE = 150
MAX_ONEHOT_CATEGORIES = 50
LEAK_CRITICAL = 0.98     # normalised single-column score at or above this: almost certainly leakage
LEAK_WARNING = 0.92      # suspiciously strong
MIN_ROWS_ERROR = 30
MIN_ROWS_WARN = 200
MIN_PER_CLASS_ERROR = 5
MIN_PER_CLASS_WARN = 30
MISSING_WARN = 0.40
MISSING_DROP = 0.90

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _finding(fid: str, severity: str, title: str, detail: str, column: Optional[str] = None,
             exclude: Optional[List[str]] = None, score: Optional[float] = None) -> Dict[str, Any]:
    f: Dict[str, Any] = {"id": fid, "severity": severity, "title": title, "detail": detail, "column": column,
                         "exclude_columns": exclude or []}
    if score is not None:
        f["score"] = round(float(score), 4)
    return f


def _norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _is_classification(y: pd.Series) -> bool:
    n_unique, n = int(y.nunique()), len(y)
    if pd.api.types.is_float_dtype(y):
        return n_unique <= 2
    if pd.api.types.is_integer_dtype(y):
        return not (n_unique > 20 or (n_unique > 10 and n_unique > 0.05 * n))
    return True


def _single_column_score(x: pd.Series, y: pd.Series, classification: bool) -> Optional[float]:
    """How well ONE column predicts the target on its own, out-of-fold, scaled to 0 (useless) .. 1 (perfect)."""
    from sklearn.model_selection import KFold, StratifiedKFold
    from sklearn.metrics import balanced_accuracy_score, r2_score, roc_auc_score
    from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor

    if pd.api.types.is_numeric_dtype(x) and not pd.api.types.is_bool_dtype(x):
        vals = x.astype(float)
        if vals.notna().sum() < 10:
            return None
        feats = pd.DataFrame({"v": vals.fillna(vals.median()), "na": vals.isna().astype(float)})
    else:
        s = x.astype(str).where(x.notna(), "__missing__")
        top = s.value_counts().index[:MAX_ONEHOT_CATEGORIES]
        if s.nunique() > MAX_ONEHOT_CATEGORIES * 4:
            return None  # identifier-like; reported separately
        feats = pd.get_dummies(s.where(s.isin(top), "__other__")).astype(float)

    n = len(y)
    min_leaf = max(5, int(0.01 * n))
    try:
        if classification:
            classes, yi = np.unique(y.astype(str), return_inverse=True)
            k = len(classes)
            counts = np.bincount(yi)
            if k < 2 or counts.min() < 3:
                return None
            splitter = StratifiedKFold(n_splits=min(3, int(counts.min())), shuffle=True, random_state=SEED)
            oof = np.zeros((n, k))
            for tr, te in splitter.split(feats, yi):
                m = DecisionTreeClassifier(max_depth=4, min_samples_leaf=min_leaf, random_state=SEED)
                m.fit(feats.iloc[tr], yi[tr])
                p = m.predict_proba(feats.iloc[te])
                for j, c in enumerate(m.classes_):
                    oof[te, c] = p[:, j]
            if k == 2:
                return max(0.0, 2 * roc_auc_score(yi, oof[:, 1]) - 1)  # AUC 0.5 -> 0, 1.0 -> 1
            bal = balanced_accuracy_score(yi, oof.argmax(axis=1))
            return max(0.0, (bal - 1 / k) / (1 - 1 / k))
        yv = y.astype(float).to_numpy()
        if np.nanstd(yv) == 0:
            return None
        oof = np.zeros(n)
        for tr, te in KFold(n_splits=3, shuffle=True, random_state=SEED).split(feats):
            m = DecisionTreeRegressor(max_depth=4, min_samples_leaf=min_leaf, random_state=SEED)
            m.fit(feats.iloc[tr], yv[tr])
            oof[te] = m.predict(feats.iloc[te])
        return max(0.0, r2_score(yv, oof))
    except ValueError:
        return None


def _hashable(df: pd.DataFrame) -> pd.DataFrame:
    """Cells holding lists/dicts can't be compared; stringify those columns instead of failing."""
    out = df
    for c in df.columns:
        if df[c].dtype == object:
            try:
                df[c].nunique()
            except TypeError:
                if out is df:
                    out = df.copy()
                out[c] = df[c].astype(str)
    return out


def assess(df: pd.DataFrame, target: str, exclude: Optional[List[str]] = None) -> Dict[str, Any]:
    """Returns {"status", "rows", "columns", "findings": [...], "suggested_exclusions": [...]}."""
    df = _hashable(df)
    findings: List[Dict[str, Any]] = []
    exclude_set = set(exclude or [])
    n_rows, n_cols = df.shape

    if target not in df.columns:
        return {"status": "critical", "rows": n_rows, "columns": n_cols, "suggested_exclusions": [],
                "findings": [_finding("target_missing_column", "critical", "Target column not found",
                                      f"The file has no column named '{target}'.")]}

    # ── the target ───────────────────────────────────────────────────────────
    y_all = df[target]
    n_missing_y = int(y_all.isna().sum())
    if n_missing_y:
        sev = "critical" if n_missing_y == n_rows else "warning"
        findings.append(_finding("target_missing_values", sev, "Some rows have no outcome",
                                 f"{n_missing_y} of {n_rows} rows have an empty '{target}'. They can't be used to learn "
                                 "from and will be dropped.", target))
    work = df[df[target].notna()].drop(columns=[c for c in exclude_set if c in df.columns and c != target])
    y = work[target]
    n = len(work)
    classification = _is_classification(y) if n else True

    if n < MIN_ROWS_ERROR:
        findings.append(_finding("too_few_rows", "critical", "Not enough data to train",
                                 f"Only {n} usable rows. Below ~{MIN_ROWS_ERROR} any model is a guess; "
                                 "a lender-grade model needs thousands.", None))
    elif n < MIN_ROWS_WARN:
        findings.append(_finding("few_rows", "warning", "Small dataset",
                                 f"{n} rows. Results will be unstable; treat accuracy numbers with caution.", None))

    if n and y.nunique() < 2:
        findings.append(_finding("single_outcome", "critical", "The outcome never changes",
                                 f"'{target}' has only one value, so there is nothing to predict.", target))
    elif n and classification:
        counts = y.astype(str).value_counts()
        smallest, smallest_label = int(counts.iloc[-1]), str(counts.index[-1])
        if smallest < MIN_PER_CLASS_ERROR:
            findings.append(_finding("class_too_rare", "critical", "An outcome has almost no examples",
                                     f"'{smallest_label}' appears {smallest} time(s). The model can't learn it "
                                     "or be evaluated on it.", target))
        elif smallest < MIN_PER_CLASS_WARN or smallest / n < 0.05:
            findings.append(_finding("imbalanced", "warning", "Very imbalanced outcomes",
                                     f"'{smallest_label}' is only {smallest / n:.1%} of rows ({smallest}). Plain accuracy is "
                                     "misleading here; judge the model by what it does to your decisions "
                                     "(see the Decisions tab).", target))

    # ── columns ──────────────────────────────────────────────────────────────
    feature_cols = [c for c in work.columns if c != target]
    suggested: List[str] = []
    for c in feature_cols:
        s = work[c]
        miss = float(s.isna().mean()) if n else 0.0
        nun = int(s.nunique(dropna=True))
        if miss >= MISSING_DROP or nun == 0:
            findings.append(_finding("empty_column", "info", f"'{c}' is almost empty",
                                     f"{miss:.0%} missing. It carries no usable information.", c, [c]))
            suggested.append(c)
        elif nun == 1:
            findings.append(_finding("constant_column", "info", f"'{c}' never varies",
                                     "Every row has the same value, so it can't help predict anything.", c, [c]))
            suggested.append(c)
        elif miss >= MISSING_WARN:
            findings.append(_finding("mostly_missing", "warning", f"'{c}' is {miss:.0%} missing",
                                     "Heavily incomplete columns are often filled in only after the outcome is known, "
                                     "or differ between training data and live data.", c))
        non_numeric = not pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s)
        is_date = non_numeric and s.dropna().astype(str).str.fullmatch(r"\d{4}-\d{2}-\d{2}").all()
        if n >= 50 and non_numeric and not is_date and nun >= 0.9 * s.notna().sum() and s.notna().sum() > 0:
            findings.append(_finding("identifier_column", "info", f"'{c}' looks like an ID",
                                     "Nearly every row has a different value. It identifies a row rather than "
                                     "describing it; it is ignored automatically.", c, [c]))
            suggested.append(c)

    # ── leakage ──────────────────────────────────────────────────────────────
    tnorm = _norm(target)
    for c in feature_cols:
        cn = _norm(c)
        if tnorm and len(tnorm) >= 3 and cn != tnorm and (tnorm in cn or (len(cn) >= 4 and cn in tnorm)):
            findings.append(_finding("name_resembles_target", "warning", f"'{c}' is named like the outcome",
                                     f"'{c}' sounds like a version of '{target}'. If it's recorded after the outcome is known, "
                                     "the model will cheat with it and fail on real applicants.", c, [c]))
    if n >= MIN_ROWS_ERROR and y.nunique() >= 2:
        sample = work.sample(n=MAX_ROWS_FOR_LEAKAGE, random_state=SEED) if n > MAX_ROWS_FOR_LEAKAGE else work
        ys = sample[target]
        cols = feature_cols[:MAX_COLUMNS_FOR_LEAKAGE]
        for c in cols:
            score = _single_column_score(sample[c], ys, classification)
            if score is None:
                continue
            if score >= LEAK_CRITICAL:
                findings.append(_finding(
                    "leakage", "critical", f"'{c}' gives away the answer",
                    f"On its own, '{c}' predicts '{target}' almost perfectly ({score:.0%} of the way from random to perfect). "
                    "That nearly always means it is recorded after the outcome (a leak). A model using it will look "
                    "perfect in testing and fail on real cases. Exclude it unless it is truly known at decision time.",
                    c, [c], score))
            elif score >= LEAK_WARNING:
                findings.append(_finding(
                    "suspicious_predictor", "warning", f"'{c}' is suspiciously predictive",
                    f"'{c}' alone explains {score:.0%} of the signal in '{target}'. Real-world predictors are rarely this "
                    "clean. Check that it is known at the moment you must decide.", c, [c], score))
    suggested = list(dict.fromkeys(suggested + [c for f in findings if f["id"] == "leakage" for c in f["exclude_columns"]]))

    # ── duplicates ───────────────────────────────────────────────────────────
    if n:
        feats_only = work[feature_cols] if feature_cols else work
        try:
            dup_mask = feats_only.duplicated(keep=False)
            n_dup_rows = int(work.duplicated().sum())
            if n_dup_rows >= max(5, int(0.02 * n)):
                findings.append(_finding("duplicate_rows", "warning", "Repeated rows",
                                         f"{n_dup_rows} rows ({n_dup_rows / n:.0%}) are exact copies. Copies can land in both "
                                         "training and test sets and inflate the score.", None))
            if feature_cols and dup_mask.any():
                grp = work[dup_mask].groupby(list(feature_cols), dropna=False)[target].nunique()
                conflicts = int((grp > 1).sum())
                if conflicts >= max(3, int(0.01 * n)):
                    findings.append(_finding("conflicting_rows", "warning", "Identical applicants with different outcomes",
                                             f"{conflicts} groups of identical rows have different outcomes. The data can't "
                                             "separate them, which caps achievable accuracy.", target))
        except (TypeError, ValueError):
            pass  # unhashable cell contents: skip duplicate checks rather than fail the report

    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], -(f.get("score") or 0), f["title"]))
    status = "critical" if any(f["severity"] == "critical" for f in findings) else (
        "warnings" if any(f["severity"] == "warning" for f in findings) else "ok")
    return {"status": status, "rows": n_rows, "usable_rows": n, "columns": n_cols, "target": target,
            "task": "classification" if classification else "regression",
            "findings": findings, "suggested_exclusions": suggested}
