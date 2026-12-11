"""
Decision engine: turns a binary classifier's probabilities into a money-optimal policy.

Vocabulary
----------
- event   : the outcome the business wants to catch (e.g. "loan defaults").
- act     : what the business does when a case is flagged (e.g. "reject the loan").
- A case is flagged when P(event) >= threshold.

Outcome values are entered as positive magnitudes and are the *cash result* of each outcome:
- value_tp : gain when a real event is flagged          (caught)
- value_tn : gain when a non-event is passed            (correctly let through)
- cost_fp  : loss when a non-event is flagged           (false alarm)
- cost_fn  : loss when a real event is passed           (missed)

Everything is estimated on the held-out test set the model never trained on, then scaled
to the business's case volume per period. Because choosing the best threshold on the same
data it is scored on is optimistic, `simulate` also reports a cross-fitted ("validated")
estimate where the threshold is always chosen on one half and scored on the other.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional

import numpy as np

THRESHOLD_GRID: np.ndarray = np.round(np.linspace(0.0, 1.0, 101), 2)
MAX_MONEY = 1e12
MIN_HOLDOUT_WARNING = 200
MIN_EVENTS_WARNING = 20
CROSS_FIT_REPEATS = 5


class DecisionInputError(ValueError):
    """Raised when inputs to the decision engine are invalid."""


@dataclass(frozen=True)
class CostModel:
    value_tp: float = 0.0
    value_tn: float = 0.0
    cost_fp: float = 0.0
    cost_fn: float = 0.0
    volume: float = 1000.0  # cases per period (e.g. applications per month)

    def validate(self) -> None:
        for name in ("value_tp", "value_tn", "cost_fp", "cost_fn"):
            v = getattr(self, name)
            if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or v > MAX_MONEY:
                raise DecisionInputError(f"{name} must be a finite number between 0 and {MAX_MONEY:.0e}.")
        if not isinstance(self.volume, (int, float)) or not math.isfinite(self.volume) \
                or self.volume <= 0 or self.volume > MAX_MONEY:
            raise DecisionInputError(f"volume must be a finite number greater than 0 and at most {MAX_MONEY:.0e}.")
        if self.value_tp == self.value_tn == self.cost_fp == self.cost_fn == 0:
            raise DecisionInputError("Enter at least one non-zero outcome value or cost.")


def _validate_arrays(y_event, p_event):
    y = np.asarray(y_event)
    p = np.asarray(p_event, dtype=float)
    if y.ndim != 1 or p.ndim != 1:
        raise DecisionInputError("y_event and p_event must be 1-D.")
    if len(y) != len(p):
        raise DecisionInputError("y_event and p_event must have the same length.")
    if len(y) == 0:
        raise DecisionInputError("No holdout cases to simulate on.")
    if not np.all(np.isfinite(p)) or p.min() < 0 or p.max() > 1:
        raise DecisionInputError("Probabilities must be finite and within [0, 1].")
    y = y.astype(bool)
    if y.all() or (~y).all():
        raise DecisionInputError("Holdout set must contain both event and non-event cases.")
    return y, p


def _counts(y: np.ndarray, p: np.ndarray, threshold: float) -> Dict[str, int]:
    flag = p >= threshold
    return {
        "tp": int(np.sum(flag & y)),
        "fp": int(np.sum(flag & ~y)),
        "tn": int(np.sum(~flag & ~y)),
        "fn": int(np.sum(~flag & y)),
    }


def _value(c: Dict[str, int], costs: CostModel) -> float:
    """Total cash value of a set of outcome counts (unscaled)."""
    return (c["tp"] * costs.value_tp + c["tn"] * costs.value_tn
            - c["fp"] * costs.cost_fp - c["fn"] * costs.cost_fn)


def _policy_point(y, p, threshold: Optional[float], costs: CostModel, flag_all: Optional[bool] = None) -> Dict:
    """Metrics for one policy. threshold=None with flag_all=True/False gives the no-model baselines."""
    n = len(y)
    if threshold is None:
        n_event = int(y.sum())
        c = ({"tp": n_event, "fp": n - n_event, "tn": 0, "fn": 0} if flag_all
             else {"tp": 0, "fp": 0, "tn": n - n_event, "fn": n_event})
    else:
        c = _counts(y, p, threshold)
    flagged = c["tp"] + c["fp"]
    events = c["tp"] + c["fn"]
    value_per_case = _value(c, costs) / n
    return {
        "threshold": None if threshold is None else float(threshold),
        **c,
        "flagged_rate": flagged / n,
        "precision": (c["tp"] / flagged) if flagged else None,
        "recall": (c["tp"] / events) if events else None,
        "value_per_case": value_per_case,
        "value_per_period": value_per_case * costs.volume,
    }


def _best_threshold(y, p, costs: CostModel) -> float:
    """Grid threshold with the highest value; ties go to the one that flags the fewest cases."""
    best_t, best_v = None, -math.inf
    for t in THRESHOLD_GRID:  # ascending, so ">=" keeps the highest tied threshold
        v = _value(_counts(y, p, t), costs)
        if v >= best_v:
            best_t, best_v = float(t), v
    return best_t


def cross_fitted_value_per_case(y_event, p_event, costs: CostModel,
                                repeats: int = CROSS_FIT_REPEATS) -> Optional[float]:
    """
    Honest value estimate: split the holdout in two stratified halves, choose the threshold on one
    half and score it on the other (both ways), averaged over `repeats` random splits.
    Returns None when either class has fewer than 4 cases (halves would be meaningless).
    """
    y, p = _validate_arrays(y_event, p_event)
    costs.validate()
    pos, neg = np.flatnonzero(y), np.flatnonzero(~y)
    if len(pos) < 4 or len(neg) < 4:
        return None

    totals = []
    for r in range(repeats):
        rng = np.random.default_rng(1000 + r)
        pos_s, neg_s = rng.permutation(pos), rng.permutation(neg)
        half_a = np.concatenate([pos_s[: len(pos_s) // 2], neg_s[: len(neg_s) // 2]])
        half_b = np.concatenate([pos_s[len(pos_s) // 2:], neg_s[len(neg_s) // 2:]])
        total = 0.0
        for fit_idx, score_idx in ((half_a, half_b), (half_b, half_a)):
            t = _best_threshold(y[fit_idx], p[fit_idx], costs)
            total += _value(_counts(y[score_idx], p[score_idx], t), costs)
        totals.append(total / len(y))
    return float(np.mean(totals))


def simulate(y_event, p_event, costs: CostModel, default_threshold: float = 0.5) -> Dict:
    """Full policy simulation for the UI and the API."""
    y, p = _validate_arrays(y_event, p_event)
    costs.validate()
    n = len(y)
    n_events = int(y.sum())

    curve = [_policy_point(y, p, float(t), costs) for t in THRESHOLD_GRID]
    best_t = _best_threshold(y, p, costs)
    optimal = _policy_point(y, p, best_t, costs)
    default = _policy_point(y, p, default_threshold, costs)

    act_on_none = _policy_point(y, p, None, costs, flag_all=False)
    act_on_all = _policy_point(y, p, None, costs, flag_all=True)
    no_model = act_on_none if act_on_none["value_per_case"] >= act_on_all["value_per_case"] else act_on_all
    no_model_name = "act_on_none" if no_model is act_on_none else "act_on_all"

    validated = cross_fitted_value_per_case(y, p, costs)

    warnings: List[str] = []
    if n < MIN_HOLDOUT_WARNING:
        warnings.append(f"Estimates come from only {n} held-out cases, so treat the money figures as rough.")
    if n_events < MIN_EVENTS_WARNING:
        warnings.append(f"Only {n_events} event cases in the holdout. Results can swing a lot with more data.")
    if validated is None:
        warnings.append("Too few cases of one class to compute a validated estimate.")
    elif validated < optimal["value_per_case"] - 1e-9 and validated <= no_model["value_per_case"]:
        warnings.append("On validation, the model does not beat the best no-model policy for these costs.")

    def per_period(v):
        return None if v is None else v * costs.volume

    return {
        "n_holdout": n,
        "n_events": n_events,
        "event_rate": n_events / n,
        "costs": asdict(costs),
        "curve": curve,
        "optimal": optimal,
        "default": default,
        "baselines": {"act_on_none": act_on_none, "act_on_all": act_on_all},
        "best_no_model_policy": no_model_name,
        "uplift_per_period": optimal["value_per_period"] - no_model["value_per_period"],
        "validated_value_per_period": per_period(validated),
        "validated_uplift_per_period": (None if validated is None
                                        else per_period(validated) - no_model["value_per_period"]),
        "warnings": warnings,
    }
