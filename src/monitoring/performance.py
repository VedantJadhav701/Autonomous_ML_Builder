import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from sklearn.metrics import accuracy_score, f1_score, mean_absolute_error, mean_squared_error, r2_score

from src.monitoring._io import path_lock, read_json, write_json
from src.monitoring.alerting import AlertManager
from src.monitoring.drift_detector import DriftDetector
from src.monitoring.logger import get_logger

logger = get_logger(__name__)

MAX_STAGED = 10_000
MAX_HISTORY = 10_000
MIN_FOR_METRICS = 10
F1_ALERT_BELOW = 0.5


class PerformanceTracker:
    """Live performance tracking for ONE model version, from predictions later matched with real outcomes."""

    def __init__(self, directory: Path, task_type: str, alerts: Optional[AlertManager] = None,
                 drift: Optional[DriftDetector] = None):
        self.dir = Path(directory)
        self.task_type = task_type
        self.staging_path = self.dir / "prediction_staging.json"
        self.history_path = self.dir / "performance_log.json"
        self.analysis_path = self.dir / "analysis_log.json"
        self.alerts = alerts or AlertManager(self.dir)
        self.drift = drift or DriftDetector(self.dir, self.alerts)

    def stage_predictions(self, request_ids: List[str], predictions: List[Any]) -> None:
        with path_lock(self.staging_path):
            staging = read_json(self.staging_path, {})
            for rid, pred in zip(request_ids, predictions):
                staging[str(rid)] = pred
            if len(staging) > MAX_STAGED:
                for key in list(staging.keys())[:-MAX_STAGED]:
                    staging.pop(key)
            write_json(self.staging_path, staging)

    def log_feedback(self, request_ids: List[str], truths: List[Any]) -> Dict[str, Any]:
        """Matches real outcomes to staged predictions. Returns how many matched and the running metrics."""
        with path_lock(self.staging_path):
            staging = read_json(self.staging_path, {})
            history = read_json(self.history_path, {"truths": [], "preds": []})
            resolved = 0
            for rid, truth in zip(request_ids, truths):
                rid = str(rid)
                if rid in staging:
                    history["truths"].append(truth)
                    history["preds"].append(staging.pop(rid))
                    resolved += 1
            if resolved:
                history["truths"] = history["truths"][-MAX_HISTORY:]
                history["preds"] = history["preds"][-MAX_HISTORY:]
                write_json(self.history_path, history)
                write_json(self.staging_path, staging)
        if resolved == 0:
            logger.warning("Feedback received but no matching request_ids found in staging.")
            return {"resolved": 0, "n_history": len(history["truths"]), "metrics": None}
        metrics = self._running_metrics(history)
        return {"resolved": resolved, "n_history": len(history["truths"]), "metrics": metrics}

    def metrics(self) -> Optional[Dict[str, Any]]:
        history = read_json(self.history_path, {"truths": [], "preds": []})
        return self._running_metrics(history, alert=False)

    def _running_metrics(self, history: Dict[str, List[Any]], alert: bool = True) -> Optional[Dict[str, Any]]:
        n = len(history["truths"])
        if n < MIN_FOR_METRICS:
            return None
        try:
            if self.task_type == "regression":
                y, p = np.asarray(history["truths"], dtype=float), np.asarray(history["preds"], dtype=float)
                metrics = {"n": n, "MAE": float(mean_absolute_error(y, p)),
                           "RMSE": float(np.sqrt(mean_squared_error(y, p))), "R2_Score": float(r2_score(y, p))}
            else:
                y = np.asarray([str(t) for t in history["truths"]])
                p = np.asarray([str(t) for t in history["preds"]])
                metrics = {"n": n, "accuracy": float(accuracy_score(y, p)),
                           "F1_Score": float(f1_score(y, p, average="weighted"))}
        except Exception as e:
            logger.error(f"Failed to calculate running metrics: {e}")
            return None
        if alert:
            self._log_correlation(metrics)
            if metrics.get("F1_Score") is not None and metrics["F1_Score"] < F1_ALERT_BELOW:
                self.alerts.send_alert(
                    "Model Performance Alert",
                    f"Running F1-Score fell below {F1_ALERT_BELOW} (current={metrics['F1_Score']:.4f}). Retraining is advised.",
                    level="CRITICAL")
        return metrics

    def _log_correlation(self, metrics: Dict[str, Any]) -> None:
        with path_lock(self.analysis_path):
            log = read_json(self.analysis_path, [])
            log.append({"timestamp": time.time(), "performance": metrics,
                        "drift_p_values": self.drift.latest_state().get("p_values", {})})
            write_json(self.analysis_path, log[-100:])
