import numpy as np
import pandas as pd
import pytest

from src.data_health import assess

REPO_SAMPLES = __import__("pathlib").Path(__file__).resolve().parent.parent / "sample_data"


def _ids(report, severity=None):
    return [f["id"] for f in report["findings"] if severity is None or f["severity"] == severity]


def _cols(report, fid):
    return [f["column"] for f in report["findings"] if f["id"] == fid]


@pytest.fixture()
def rng():
    return np.random.default_rng(1)


def _base(rng, n=1000):
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    y = (x1 + 0.5 * x2 + rng.normal(0, 1.0, n) > 0).astype(int)
    return pd.DataFrame({"x1": x1, "x2": x2, "city": rng.choice(["a", "b", "c"], n), "default": y})


def test_clean_data_has_no_critical_findings(rng):
    r = assess(_base(rng), "default")
    assert r["status"] in ("ok", "warnings") and "leakage" not in _ids(r)
    assert r["task"] == "classification" and r["usable_rows"] == 1000


def test_numeric_leak_is_critical_and_suggested_for_exclusion(rng):
    df = _base(rng)
    df["collections_status"] = df["default"] * 100 + rng.normal(0, 1, len(df))  # known only after default
    r = assess(df, "default")
    assert "collections_status" in _cols(r, "leakage")
    assert r["status"] == "critical" and r["suggested_exclusions"] == ["collections_status"]


def test_categorical_leak_is_caught(rng):
    df = _base(rng)
    df["outcome_text"] = np.where(df["default"] == 1, "charged_off", "paid")
    assert "outcome_text" in _cols(assess(df, "default"), "leakage")


def test_leak_is_found_in_a_regression_target(rng):
    n = 800
    x = rng.normal(size=n)
    y = 3 * x + rng.normal(0, 1, n)
    df = pd.DataFrame({"x": x, "price_with_tax": y * 1.2 + 5, "noise": rng.normal(size=n), "price": y})
    assert "price_with_tax" in _cols(assess(df, "price"), "leakage")


def test_multiclass_leak(rng):
    n = 900
    tier = rng.choice(["low", "mid", "high"], n)
    df = pd.DataFrame({"x": rng.normal(size=n), "tier_code": pd.Series(tier).map({"low": 0, "mid": 1, "high": 2}), "tier": tier})
    assert "tier_code" in _cols(assess(df, "tier"), "leakage")


def test_strong_but_legitimate_feature_is_not_flagged_critical(rng):
    n = 1500
    x = rng.normal(size=n)
    y = (x + rng.normal(0, 1.2, n) > 0).astype(int)  # AUC around 0.8: strong, plausible
    r = assess(pd.DataFrame({"x": x, "other": rng.normal(size=n), "y": y}), "y")
    assert "leakage" not in _ids(r) and "suspicious_predictor" not in _ids(r)


def test_name_that_embeds_target_is_warned(rng):
    df = _base(rng)
    df["default_flag_v2"] = rng.normal(size=len(df))
    assert "default_flag_v2" in _cols(assess(df, "default"), "name_resembles_target")


def test_missing_target_column():
    r = assess(pd.DataFrame({"a": [1, 2]}), "nope")
    assert r["status"] == "critical" and _ids(r) == ["target_missing_column"]


def test_target_with_empty_rows_and_unusable_data(rng):
    df = _base(rng, 100)
    df.loc[:9, "default"] = np.nan
    r = assess(df, "default")
    assert "target_missing_values" in _ids(r) and r["usable_rows"] == 90
    tiny = assess(_base(rng, 15), "default")
    assert "too_few_rows" in _ids(tiny, "critical")


def test_single_outcome_and_rare_class(rng):
    df = _base(rng, 300)
    df["default"] = 1
    assert "single_outcome" in _ids(assess(df, "default"), "critical")
    df2 = _base(rng, 300)
    df2["default"] = 0
    df2.loc[:1, "default"] = 1
    assert "class_too_rare" in _ids(assess(df2, "default"), "critical")


def test_imbalance_warning(rng):
    df = _base(rng, 2000)
    df["default"] = (rng.random(2000) < 0.03).astype(int)
    assert "imbalanced" in _ids(assess(df, "default"), "warning")


def test_column_quality_findings(rng):
    df = _base(rng, 400)
    df["const"] = 7
    df["empty"] = np.nan
    df["mostly_gone"] = np.where(rng.random(400) < 0.5, np.nan, 1.0) + rng.normal(size=400)
    df["customer_id"] = [f"C{i}" for i in range(400)]
    r = assess(df, "default")
    assert "const" in _cols(r, "constant_column") and "empty" in _cols(r, "empty_column")
    assert "mostly_gone" in _cols(r, "mostly_missing") and "customer_id" in _cols(r, "identifier_column")
    assert {"const", "empty", "customer_id"} <= set(r["suggested_exclusions"])


def test_duplicates_and_conflicts(rng):
    base = _base(rng, 300)
    df = pd.concat([base, base.iloc[:60]], ignore_index=True)
    assert "duplicate_rows" in _ids(assess(df, "default"))
    conflict = base.copy()
    flipped = base.iloc[:50].copy()
    flipped["default"] = 1 - flipped["default"]
    assert "conflicting_rows" in _ids(assess(pd.concat([conflict, flipped], ignore_index=True), "default"))


def test_excluding_a_column_removes_its_finding(rng):
    df = _base(rng)
    df["leak"] = df["default"] * 5.0
    assert "leakage" in _ids(assess(df, "default"))
    after = assess(df, "default", exclude=["leak"])
    assert "leakage" not in _ids(after) and after["status"] != "critical"


def test_deterministic(rng):
    df = _base(rng)
    df["leak"] = df["default"] + rng.normal(0, 0.01, len(df))
    assert assess(df, "default") == assess(df, "default")


def test_weird_inputs_do_not_crash(rng):
    df = _base(rng, 200)
    df["mixed"] = [1, "a", None, 2.5] * 50
    df["boolean"] = rng.random(200) > 0.5
    df["lists"] = [[1, 2]] * 200
    df["dt"] = pd.date_range("2020-01-01", periods=200)
    assert assess(df, "default")["rows"] == 200
    assert assess(pd.DataFrame(columns=["a", "b"]), "b")["status"] == "critical"
    assert assess(pd.DataFrame({"y": [1, 2, 3]}), "y")["status"] == "critical"  # no features, too few rows


@pytest.mark.parametrize("fname,target", [("credit_default_classification.csv", "default"),
                                          ("house_price_regression.csv", "price")])
def test_shipped_sample_datasets_are_not_flagged_as_leaky(fname, target):
    r = assess(pd.read_csv(REPO_SAMPLES / fname), target)
    assert "leakage" not in _ids(r), r["findings"]
