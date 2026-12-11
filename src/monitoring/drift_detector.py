from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from scipy.stats import chisquare, ks_2samp

from src.monitoring._io import path_lock, read_json, write_json
from src.monitoring.alerting import AlertManager
from src.monitoring.logger import get_logger

logger = get_logger(__name__)

MIN_TEST_ROWS = 30        # below this a drift test is statistically meaningless
WINDOW_ROWS = 1000        # rolling window of recent production inputs
BASELINE_SAMPLE = 1000
P_THRESHOLD = 0.05        # family-wise false-alarm rate; split across the features tested (Bonferroni)
UNSEEN_MASS = 1e-3        # expected share given to categories never seen in training


class DriftDetector:
    """Drift monitoring for ONE model version: baselines from training data vs. recent production inputs."""

    def __init__(self, directory: Path, alerts: Optional[AlertManager] = None):
        self.dir = Path(directory)
        self.baseline_path = self.dir / "drift_baselines.json"
        self.window_path = self.dir / "recent_inputs.json"
        self.state_path = self.dir / "drift_state.json"
        self.alerts = alerts or AlertManager(self.dir)

    # ── training time ────────────────────────────────────────────────────────
    def calculate_baselines(self, df: pd.DataFrame) -> None:
        baselines: Dict[str, Any] = {}
        for col in df.columns:
            series = df[col].dropna()
            if len(series) == 0:
                continue
            if pd.api.types.is_numeric_dtype(series):
                samples = series.sample(n=min(len(series), BASELINE_SAMPLE), random_state=42).astype(float).tolist()
                baselines[str(col)] = {"type": "numeric", "samples": samples}
            else:
                freqs = series.astype(str).value_counts(normalize=True).to_dict()
                baselines[str(col)] = {"type": "categorical", "frequencies": {str(k): float(v) for k, v in freqs.items()}}
        write_json(self.baseline_path, baselines)
        logger.info(f"Drift baselines saved for {len(baselines)} features at {self.baseline_path}.")

    # ── inference time ───────────────────────────────────────────────────────
    def observe(self, df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        """Adds served inputs to the rolling window and tests the window once it is large enough."""
        if df.empty:
            return None
        with path_lock(self.window_path):
            window = read_json(self.window_path, [])
            window.extend(df.astype(object).where(df.notna(), None).to_dict(orient="records"))
            window = window[-WINDOW_ROWS:]
            write_json(self.window_path, window)
        if len(window) < MIN_TEST_ROWS:
            return None
        return self.check_drift(pd.DataFrame(window))

    def check_drift(self, input_df: pd.DataFrame) -> Dict[str, Any]:
        """Tests a batch against the baselines. Returns p-values per feature and what drifted."""
        baselines = read_json(self.baseline_path, None)
        result: Dict[str, Any] = {"p_values": {}, "drifted": [], "unknown_features": [], "n_rows": len(input_df)}
        if not baselines:
            logger.warning("Drift baselines not found. Skipping drift detection.")
            return result
        if len(input_df) < MIN_TEST_ROWS:
            return result

        for col in input_df.columns:
            base = baselines.get(str(col))
            if base is None:
                result["unknown_features"].append(str(col))
                continue
            series = input_df[col].dropna()
            if len(series) < MIN_TEST_ROWS:
                continue
            p_value: Optional[float] = None
            if base["type"] == "numeric":
                numeric = pd.to_numeric(series, errors="coerce").dropna()
                if len(numeric) >= MIN_TEST_ROWS and base["samples"]:
                    p_value = float(ks_2samp(base["samples"], numeric.astype(float).tolist()).pvalue)
            else:
                p_value = self._categorical_p(base["frequencies"], series.astype(str))
            if p_value is None or not np.isfinite(p_value):
                continue
            result["p_values"][str(col)] = p_value

        # Testing many features at p<0.05 each would raise false alarms on healthy data, so the threshold
        # is divided by the number of features actually tested.
        threshold = P_THRESHOLD / max(1, len(result["p_values"]))
        result["threshold"] = threshold
        result["drifted"] = [c for c, p in result["p_values"].items() if p < threshold]

        for col in result["drifted"]:
            kind = baselines[col]["type"]
            self.alerts.send_alert(
                "Numerical Drift Alert" if kind == "numeric" else "Categorical Drift Alert",
                f"Feature '{col}' shifted from its training distribution (p-value={result['p_values'][col]:.4f}).")
        if result["unknown_features"]:
            logger.warning(f"Features not in training baseline: {result['unknown_features']}")
        write_json(self.state_path, {"p_values": result["p_values"], "drifted": result["drifted"], "n_rows": result["n_rows"]})
        return result

    @staticmethod
    def _categorical_p(base_freqs: Dict[str, float], values: pd.Series) -> Optional[float]:
        counts = values.value_counts().to_dict()
        n = int(sum(counts.values()))
        if n == 0 or not base_freqs:
            return None
        cats: List[str] = list(base_freqs)
        obs = [float(counts.get(c, 0)) for c in cats]
        obs.append(float(n - sum(obs)))  # everything unseen in training goes to one extra bin
        probs = np.array([base_freqs[c] for c in cats] + [0.0], dtype=float) * (1 - UNSEEN_MASS)
        probs[-1] = UNSEEN_MASS
        probs = probs / probs.sum()
        return float(chisquare(f_obs=obs, f_exp=probs * n).pvalue)

    def latest_state(self) -> Dict[str, Any]:
        return read_json(self.state_path, {"p_values": {}, "drifted": [], "n_rows": 0})
