import numpy as np
import pandas as pd
import pytest

from src.monitoring import alerting
from src.monitoring.alerting import AlertManager
from src.monitoring.drift_detector import MIN_TEST_ROWS, DriftDetector
from src.monitoring.performance import PerformanceTracker


@pytest.fixture(autouse=True)
def clear_cooldowns():
    alerting._last_sent.clear()


def _train_df(n=500, seed=0):
    rng = np.random.default_rng(seed)
    return pd.DataFrame({"x": rng.normal(0, 1, n), "city": rng.choice(["a", "b", "c"], n, p=[0.5, 0.3, 0.2])})


def test_alerts_are_isolated_persisted_and_rate_limited(tmp_path):
    a1, a2 = AlertManager(tmp_path / "v1"), AlertManager(tmp_path / "v2")
    assert a1.send_alert("T", "first") is True
    assert a1.send_alert("T", "dup") is False          # cooldown
    assert a2.send_alert("T", "other scope") is True   # separate scope, separate cooldown
    assert [a["message"] for a in a1.get_history()] == ["first"]
    assert [a["message"] for a in a2.get_history()] == ["other scope"]
    assert AlertManager(tmp_path / "v1").get_history()[0]["message"] == "first"  # persisted


def test_alert_history_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(alerting, "ALERT_WINDOW_SEC", 0)
    a = AlertManager(tmp_path)
    for i in range(70):
        a.send_alert(f"t{i}", "m")
    assert len(a.get_history()) == 50


def test_no_drift_on_same_distribution(tmp_path):
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    r = d.check_drift(_train_df(300, seed=1))
    assert set(r["p_values"]) == {"x", "city"} and r["threshold"] == pytest.approx(0.025)


def test_false_alarm_rate_on_healthy_data_is_low(tmp_path, monkeypatch):
    monkeypatch.setattr(alerting, "ALERT_WINDOW_SEC", 0)
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    flagged = sum(bool(d.check_drift(_train_df(300, seed=100 + i))["drifted"]) for i in range(60))
    assert flagged <= 10  # nominal family-wise rate is 5% (about 3 of 60); uncorrected testing gives roughly 6


def test_numeric_and_categorical_drift_detected(tmp_path):
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    rng = np.random.default_rng(5)
    shifted = pd.DataFrame({"x": rng.normal(2.5, 1, 200), "city": rng.choice(["a", "b", "c"], 200, p=[0.05, 0.05, 0.9])})
    r = d.check_drift(shifted)
    assert set(r["drifted"]) == {"x", "city"}
    titles = {a["title"] for a in AlertManager(tmp_path).get_history()}
    assert titles == {"Numerical Drift Alert", "Categorical Drift Alert"}
    assert d.latest_state()["drifted"] == r["drifted"]


def test_unseen_categories_do_not_crash_and_count_as_drift(tmp_path):
    # Regression: the old chi-square raised (observed/expected sums differed) and the error was swallowed.
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    new_cats = pd.DataFrame({"x": np.random.default_rng(2).normal(0, 1, 100), "city": ["zzz"] * 100})
    r = d.check_drift(new_cats)
    assert "city" in r["drifted"]


def test_small_batches_are_not_tested(tmp_path):
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    r = d.check_drift(pd.DataFrame({"x": [50.0] * (MIN_TEST_ROWS - 1), "city": ["a"] * (MIN_TEST_ROWS - 1)}))
    assert r["p_values"] == {} and r["drifted"] == []


def test_missing_baselines_skip_quietly(tmp_path):
    assert DriftDetector(tmp_path).check_drift(_train_df(100))["p_values"] == {}


def test_unknown_feature_is_reported(tmp_path):
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    df = _train_df(100, seed=3)
    df["surprise"] = 1.0
    assert d.check_drift(df)["unknown_features"] == ["surprise"]


def test_rolling_window_accumulates_single_rows_then_tests(tmp_path):
    d = DriftDetector(tmp_path)
    d.calculate_baselines(_train_df())
    results = [d.observe(pd.DataFrame({"x": [8.0], "city": ["c"]})) for _ in range(MIN_TEST_ROWS + 5)]
    assert all(r is None for r in results[: MIN_TEST_ROWS - 1])  # window too small to test
    assert results[-1] is not None and "x" in results[-1]["drifted"]


def test_drift_state_is_per_directory(tmp_path):
    d1, d2 = DriftDetector(tmp_path / "a"), DriftDetector(tmp_path / "b")
    d1.calculate_baselines(_train_df())
    d1.check_drift(pd.DataFrame({"x": np.random.default_rng(1).normal(9, 1, 80), "city": ["a"] * 80}))
    assert d1.latest_state()["drifted"] and d2.latest_state()["drifted"] == []


def test_performance_matches_feedback_and_computes_metrics(tmp_path):
    t = PerformanceTracker(tmp_path, "classification")
    ids = [f"r{i}" for i in range(20)]
    preds = ["yes", "no"] * 10
    t.stage_predictions(ids, preds)
    out = t.log_feedback(ids[:5], ["yes", "no", "yes", "no", "no"])  # 4 right, last one wrong
    assert out["resolved"] == 5 and out["metrics"] is None            # < 10 samples: no metrics yet
    out = t.log_feedback(ids[5:], ["no", "yes"] * 7 + ["x"][:1])      # 15 given for 15 ids
    assert out["resolved"] == 15 and out["n_history"] == 20
    assert out["metrics"]["n"] == 20 and 0 <= out["metrics"]["accuracy"] <= 1
    assert t.log_feedback(["unknown"], ["yes"])["resolved"] == 0
    assert t.log_feedback(ids[:1], ["yes"])["resolved"] == 0           # already resolved, can't count twice


def test_performance_types_are_normalised(tmp_path):
    # JSON truths often arrive as ints while labels are strings: "1" must equal 1.
    t = PerformanceTracker(tmp_path, "classification")
    ids = [f"r{i}" for i in range(12)]
    t.stage_predictions(ids, ["1", "0"] * 6)
    out = t.log_feedback(ids, [1, 0] * 6)
    assert out["metrics"]["accuracy"] == 1.0


def test_performance_regression_metrics(tmp_path):
    t = PerformanceTracker(tmp_path, "regression")
    ids = [f"r{i}" for i in range(12)]
    t.stage_predictions(ids, [float(i) for i in range(12)])
    m = t.log_feedback(ids, [float(i) + 1 for i in range(12)])["metrics"]
    assert m["MAE"] == pytest.approx(1.0) and "R2_Score" in m and "F1_Score" not in m


def test_bad_performance_raises_critical_alert(tmp_path):
    t = PerformanceTracker(tmp_path, "classification")
    ids = [f"r{i}" for i in range(20)]
    t.stage_predictions(ids, ["a"] * 20)
    t.log_feedback(ids, ["b"] * 20)
    hist = AlertManager(tmp_path).get_history()
    assert hist and hist[0]["level"] == "CRITICAL"


def test_performance_state_is_per_directory(tmp_path):
    t1, t2 = PerformanceTracker(tmp_path / "a", "classification"), PerformanceTracker(tmp_path / "b", "classification")
    t1.stage_predictions(["r1"], ["x"])
    assert t2.log_feedback(["r1"], ["x"])["resolved"] == 0  # tenant B can't resolve tenant A's request id


def test_corrupt_files_do_not_crash(tmp_path):
    (tmp_path / "prediction_staging.json").write_text("{not json")
    t = PerformanceTracker(tmp_path, "classification")
    t.stage_predictions(["r1"], ["x"])  # recovers by starting over
    assert t.log_feedback(["r1"], ["x"])["resolved"] == 1
