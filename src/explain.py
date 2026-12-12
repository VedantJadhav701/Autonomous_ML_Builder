"""
Explanations for models SHAP cannot open up (the stacked ensembles used from 1,000 rows upwards).

Contributions are estimated by permutation against a small reference sample of the training data. They describe the
model that actually serves predictions (not one member of the ensemble), in probability units for classification
(the last class) and in target units for regression, and they add up to "this row minus the reference average".
"""
from __future__ import annotations

from typing import Any

import numpy as np
import shap

BACKGROUND_ROWS = 30
SEED = 42


def _dense(X: Any) -> np.ndarray:
    return np.asarray(X.toarray() if hasattr(X, "toarray") else X, dtype=float)


class SampledExplainer:
    """Offers the same ``shap_values(X)`` call as SHAP's explainers, for any fitted estimator.

    Only the reference sample is pickled. The estimator is already in pipeline.joblib, so it is re-attached with
    ``bind`` after loading instead of being stored a second time.
    """

    def __init__(self, model: Any, X_reference: Any):
        X = _dense(X_reference)
        rows = np.random.default_rng(SEED).choice(len(X), min(BACKGROUND_ROWS, len(X)), replace=False)
        self.background = X[rows]
        self.model = model

    def bind(self, model: Any) -> "SampledExplainer":
        self.model = model
        return self

    def __getstate__(self):
        return {"background": self.background}

    def __setstate__(self, state):
        self.background = state["background"]
        self.model = None

    def _output(self, X: np.ndarray) -> np.ndarray:
        if hasattr(self.model, "predict_proba"):
            return self.model.predict_proba(X)[:, -1]
        return self.model.predict(X)

    def shap_values(self, X: Any) -> np.ndarray:
        """Returns one contribution per (row, feature)."""
        if self.model is None:
            raise RuntimeError("Explainer is not attached to a model.")
        X = _dense(X)
        masker = shap.maskers.Independent(self.background, max_samples=len(self.background))
        explainer = shap.PermutationExplainer(self._output, masker, seed=SEED)
        # Two passes over every feature (the minimum is one), so cost grows linearly with the column count.
        result = explainer(X, max_evals=2 * (2 * X.shape[1] + 1), silent=True)
        return np.asarray(result.values)
