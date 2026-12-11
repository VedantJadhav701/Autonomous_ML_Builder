import math

import numpy as np
import pytest

from src.decision_engine import (
    THRESHOLD_GRID,
    CostModel,
    DecisionInputError,
    cross_fitted_value_per_case,
    simulate,
)

# 4 cases: two events (p=0.9, 0.6), two non-events (p=0.4, 0.1)
Y = np.array([1, 1, 0, 0])
P = np.array([0.9, 0.6, 0.4, 0.1])
COSTS = CostModel(value_tn=10, cost_fn=100, volume=4)


def test_hand_computed_case():
    r = simulate(Y, P, COSTS)
    # Default threshold 0.5 flags both events: tp=2, tn=2 -> 2*10 = 20 total, 5/case, 20/period
    d = r["default"]
    assert (d["tp"], d["fp"], d["tn"], d["fn"]) == (2, 0, 2, 0)
    assert d["value_per_case"] == pytest.approx(5.0)
    assert d["value_per_period"] == pytest.approx(20.0)
    assert d["precision"] == 1.0 and d["recall"] == 1.0

    # Act on none: tn=2 (+20), fn=2 (-200) -> -180 total
    assert r["baselines"]["act_on_none"]["value_per_period"] == pytest.approx(-180.0)
    # Act on all: tp=2, fp=2, no costs set for those -> 0
    assert r["baselines"]["act_on_all"]["value_per_period"] == pytest.approx(0.0)
    assert r["best_no_model_policy"] == "act_on_all"

    # Any threshold in (0.4, 0.6] is optimal; ties resolve to the highest (fewest flagged)
    assert r["optimal"]["threshold"] == pytest.approx(0.6)
    assert r["optimal"]["value_per_period"] == pytest.approx(20.0)
    assert r["uplift_per_period"] == pytest.approx(20.0)

    # Too few cases per class for a validated estimate
    assert r["validated_value_per_period"] is None
    assert r["validated_uplift_per_period"] is None
    assert any("validated" in w for w in r["warnings"])
    assert r["n_holdout"] == 4 and r["n_events"] == 2 and r["event_rate"] == 0.5


def test_curve_covers_grid_and_counts_are_consistent():
    r = simulate(Y, P, COSTS)
    assert len(r["curve"]) == len(THRESHOLD_GRID) == 101
    assert r["curve"][0]["threshold"] == 0.0 and r["curve"][-1]["threshold"] == 1.0
    prev_flagged = 2.0
    for pt in r["curve"]:
        assert pt["tp"] + pt["fp"] + pt["tn"] + pt["fn"] == 4
        assert pt["flagged_rate"] <= prev_flagged + 1e-12  # flagged share never rises with threshold
        prev_flagged = pt["flagged_rate"]


def test_optimal_is_max_of_curve_on_random_data():
    rng = np.random.default_rng(0)
    y = rng.random(2000) < 0.2
    p = np.clip(0.2 + 0.5 * (y - 0.2) + rng.normal(0, 0.2, 2000), 0, 1)
    costs = CostModel(value_tp=0, value_tn=3000, cost_fp=0, cost_fn=40000, volume=10000)
    r = simulate(y, p, costs)
    best_curve = max(pt["value_per_period"] for pt in r["curve"])
    assert r["optimal"]["value_per_period"] == pytest.approx(best_curve)
    # Model with real signal should beat the best no-model policy, also on validation
    assert r["uplift_per_period"] > 0
    assert r["validated_uplift_per_period"] > 0
    # Validated estimate can't exceed the in-sample optimum by more than noise
    assert r["validated_value_per_period"] <= r["optimal"]["value_per_period"] + 1e-6


def test_no_signal_model_is_flagged_on_validation():
    # Symmetric costs on pure-noise scores: any in-sample gain over the no-model policy is overfit.
    costs = CostModel(value_tp=1, value_tn=1, cost_fp=1, cost_fn=1, volume=200)
    in_sample, validated = 0.0, 0.0
    for seed in range(20):
        rng = np.random.default_rng(seed)
        y = rng.random(200) < 0.5
        p = rng.random(200)
        r = simulate(y, p, costs)
        assert r["uplift_per_period"] >= 0  # baselines lie on the grid, so in-sample never loses
        in_sample += r["uplift_per_period"]
        validated += r["validated_uplift_per_period"]
    assert in_sample > 0                  # noise looks profitable in-sample...
    assert validated < 0.5 * in_sample    # ...validation removes most of that illusion


def test_no_possible_gain_gives_zero_uplift():
    # Flagging earns nothing (value_tp = cost_fp = 0) and passing events costs as much as non-events earn:
    # the best policy is never to flag, so the model adds exactly nothing.
    rng = np.random.default_rng(1)
    y = rng.random(1000) < 0.3
    p = rng.random(1000)
    r = simulate(y, p, CostModel(value_tn=1, cost_fn=1, volume=1000))
    assert r["optimal"]["tp"] + r["optimal"]["fp"] == 0
    assert r["uplift_per_period"] == pytest.approx(0.0)
    assert r["validated_uplift_per_period"] == pytest.approx(0.0)


def test_scaling_with_volume_is_linear():
    a = simulate(Y, P, CostModel(value_tn=10, cost_fn=100, volume=4))
    b = simulate(Y, P, CostModel(value_tn=10, cost_fn=100, volume=400))
    assert b["optimal"]["value_per_period"] == pytest.approx(100 * a["optimal"]["value_per_period"])
    assert a["optimal"]["threshold"] == b["optimal"]["threshold"]


def test_cross_fit_is_deterministic():
    rng = np.random.default_rng(2)
    y = rng.random(500) < 0.4
    p = np.clip(y * 0.3 + rng.random(500) * 0.7, 0, 1)
    c = CostModel(value_tn=5, cost_fn=20)
    assert cross_fitted_value_per_case(y, p, c) == cross_fitted_value_per_case(y, p, c)


def test_small_holdout_warnings():
    r = simulate(Y, P, COSTS)
    assert any("held-out cases" in w for w in r["warnings"])
    assert any("event cases" in w for w in r["warnings"])


@pytest.mark.parametrize("y,p,msg", [
    ([1, 0], [0.5], "same length"),
    ([], [], "No holdout"),
    ([1, 0], [0.5, 1.2], "within"),
    ([1, 0], [0.5, float("nan")], "within"),
    ([1, 1], [0.5, 0.6], "both event"),
    ([[1, 0]], [[0.5, 0.5]], "1-D"),
])
def test_invalid_arrays(y, p, msg):
    with pytest.raises(DecisionInputError, match=msg):
        simulate(y, p, COSTS)


@pytest.mark.parametrize("costs,msg", [
    (CostModel(value_tn=-1, cost_fn=1), "value_tn"),
    (CostModel(cost_fn=math.inf), "cost_fn"),
    (CostModel(cost_fp=float("nan"), cost_fn=1), "cost_fp"),
    (CostModel(cost_fn=2e12), "cost_fn"),
    (CostModel(cost_fn=1, volume=0), "volume"),
    (CostModel(cost_fn=1, volume=-5), "volume"),
    (CostModel(), "non-zero"),
])
def test_invalid_costs(costs, msg):
    with pytest.raises(DecisionInputError, match=msg):
        simulate(Y, P, costs)


def test_result_is_json_serialisable():
    import json
    rng = np.random.default_rng(3)
    y = rng.random(300) < 0.3
    p = rng.random(300)
    json.dumps(simulate(y, p, CostModel(value_tn=1, cost_fn=4)), allow_nan=False)
