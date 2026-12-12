"""
One training run, from CSV bytes to a saved, versioned model.

Pure with respect to the web app: it takes explicit inputs, writes only into the store, and holds no
global state, so several customers can train at once without touching each other.
"""

from __future__ import annotations

import io
import json
import shutil
import time
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

import joblib
import numpy as np
import pandas as pd

from src import cleaning
from src.data_health import assess
from src.explain import SampledExplainer
from src.monitoring.drift_detector import DriftDetector
from src.monitoring.logger import get_logger
from src.store import Store

logger = get_logger(__name__)

STAGE_LABELS = [
    "Profiling Data",
    "Feature Engineering",
    "Selecting Model",
    "Training + Tuning",
    "Evaluating Model",
    "Deploying Model",
]
TOTAL_STEPS = len(STAGE_LABELS)
MAX_ROWS = 50_000
# Forests saved uncompressed reach tens of MB on ~10k rows; hosted buckets often cap objects at 50 MB.
# zlib level 3 shrinks them several times over and joblib.load detects it, so old files still load.
ARTIFACT_COMPRESSION = 3


class TrainingError(ValueError):
    """A problem with the user's data or request (shown to them as-is)."""


def json_default(o: Any):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def detect_task(raw_target: pd.Series, task_hint: str) -> bool:
    """True when the target should be treated as regression."""
    n_unique, n_total = int(raw_target.nunique()), len(raw_target)
    is_float = pd.api.types.is_float_dtype(raw_target)
    is_int = pd.api.types.is_integer_dtype(raw_target)
    is_str = raw_target.dtype == object or str(raw_target.dtype) in ("category", "str", "string")
    if is_float:
        continuous = n_unique > 2
    elif is_int:
        continuous = n_unique > 20 or (n_unique > 10 and n_unique > 0.05 * n_total)
    else:
        continuous = False
    if task_hint == "regression":
        return True
    if task_hint == "auto":
        return continuous and not is_str
    return False


def build_decision_data(pipeline, X_test, y_test, is_regression: bool, target_mapping) -> Tuple[Optional[Dict[str, Any]], Optional[str], list]:
    """Holdout probabilities for the decision simulator (binary classification only)."""
    if is_regression:
        return None, "The decision simulator needs a yes/no (binary) target. This model predicts a number.", []
    try:
        classes = list(pipeline.classes_)
    except AttributeError:
        return None, "This model does not expose its classes.", []
    labels = [(target_mapping or {}).get(str(c), str(c)) for c in classes]
    if len(classes) != 2:
        return None, (f"The decision simulator needs a yes/no (binary) target. "
                      f"This target has {len(classes)} classes."), labels
    if not hasattr(pipeline, "predict_proba"):
        return None, "This model cannot output probabilities.", labels
    try:
        proba = np.asarray(pipeline.predict_proba(X_test), dtype=float)
    except Exception as ex:
        logger.warning(f"predict_proba failed on holdout (decision simulator disabled): {ex}")
        return None, "The model failed to output probabilities on the holdout set.", labels
    y_arr = np.asarray(y_test)
    if proba.shape != (len(y_arr), 2) or len(np.unique(y_arr)) != 2:
        return None, "The holdout set does not contain both outcomes, so decisions cannot be priced.", labels
    y_idx = np.array([classes.index(v) for v in y_arr], dtype=np.int8)
    return {"y_idx": y_idx, "proba": proba, "labels": labels}, None, labels


def run_training(store: Store, job_id: str, owner_id: str, csv_bytes: bytes, params: Dict[str, Any],
                 on_stage: Callable[[int], None]) -> Dict[str, Any]:
    """Trains, evaluates and saves a new model version. Returns the result dict shown in the UI."""
    from lightgbm import LGBMClassifier, LGBMRegressor
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
    from sklearn.model_selection import train_test_split
    from sklearn.preprocessing import LabelEncoder

    from src.data_profiler import DataProfiler
    from src.evaluation import EvaluationEngine
    from src.feature_engineering import FeatureEngineeringPipeline
    from src.models import ModelSelectionEngine
    from src.tuner import HyperparameterTuner

    target_col = params["target_column"]
    task_hint = params.get("task_type", "auto")
    aggressive = bool(params.get("aggressive", False))
    existing_model_id = params.get("model_id")
    activate = bool(params.get("activate", True))
    t_start = time.time()

    existing = None
    if existing_model_id:
        existing = store.get_model(owner_id, existing_model_id)
        if existing is None:
            raise TrainingError("The model you are adding a version to no longer exists.")
        if existing["target_col"] != target_col:
            raise TrainingError(f"This model predicts '{existing['target_col']}'. All versions must share the "
                                f"same target column, but you chose '{target_col}'.")

    model_id = existing["id"] if existing else str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    vdir = store.version_dir(owner_id, model_id, version_id, create=True)

    try:
        # ── 1. Profile ───────────────────────────────────────────────────────
        on_stage(0)
        try:
            # Read every cell as text; src/cleaning.py decides what each column is, the same way for every source.
            df_raw = pd.read_csv(io.BytesIO(csv_bytes), dtype=str, keep_default_na=False)
        except Exception as e:
            raise TrainingError(f"Could not read the CSV: {e}")
        if len(df_raw) > MAX_ROWS:
            df_raw = df_raw.sample(MAX_ROWS, random_state=42).reset_index(drop=True)
        if target_col not in df_raw.columns:
            raise TrainingError(f"Target column '{target_col}' not found in CSV. Available: {list(df_raw.columns)}")

        excluded = [c for c in dict.fromkeys(params.get("exclude_columns") or [])
                    if isinstance(c, str) and c in df_raw.columns and c != target_col]
        df_raw, recipe, changes = cleaning.fit(df_raw)
        try:
            data_health = assess(df_raw, target_col, exclude=excluded)
        except Exception as ex:  # a diagnostic must never block training
            logger.warning(f"Data health check failed (non-fatal): {ex}")
            data_health = None
        if excluded:
            df_raw = df_raw.drop(columns=excluded)

        cleaned_csv = df_raw.to_csv(index=False)  # what the user downloads: every column and row, as cleaned
        no_result = int(df_raw[target_col].isna().sum())
        if no_result:
            changes.append({"column": target_col, "count": no_result, "examples": [],
                            "change": "Rows with no result were not used for training (nothing was filled in)"})
            df_raw = df_raw[df_raw[target_col].notna()].reset_index(drop=True)

        raw_target = df_raw[target_col]
        if pd.api.types.is_float_dtype(raw_target) and len(raw_target) and (raw_target == raw_target.round()).all():
            raw_target = df_raw[target_col] = raw_target.astype("int64")
        if len(raw_target) < 10:
            raise TrainingError("The target column has fewer than 10 non-empty values.")
        is_regression = detect_task(raw_target, task_hint)
        task_type = "regression" if is_regression else "classification"
        if existing and existing["task_type"] != task_type:
            raise TrainingError(f"This model is a {existing['task_type']} model, but this data looks like "
                                f"{task_type}. Create a new model instead.")
        logger.info(f"[{job_id[:8]}] task={task_type.upper()} unique={raw_target.nunique()}/{len(raw_target)}")

        feature_schema = DataProfiler.build_feature_schema(df_raw, target_col)
        model_input = cleaning.expand_dates(df_raw, recipe)
        X, y, feature_layout = DataProfiler.profile_and_prepare(model_input, target_col)
        unused = [str(c) for c in model_input.columns if c != target_col and c not in X.columns]
        changes += [{"column": c, "count": 0, "examples": [],
                     "change": "Not used by the model: empty, never varies, an ID, or too many different text values"}
                    for c in unused]
        n_samples, n_features = X.shape
        if n_features == 0:
            raise TrainingError("No usable features found after profiling. Check that the dataset has "
                                "feature columns besides the target.")

        # ── 2. Feature engineering ───────────────────────────────────────────
        on_stage(1)
        candidate = ModelSelectionEngine.get_model_candidate(
            n_samples, n_features, is_sparse=False, is_regression=is_regression, aggressive=aggressive)
        is_tree = isinstance(candidate, (LGBMClassifier, LGBMRegressor, RandomForestClassifier, RandomForestRegressor))
        preprocessor = FeatureEngineeringPipeline.build_preprocessor(feature_layout, is_tree_model=is_tree)

        # ── 3. Select model ──────────────────────────────────────────────────
        on_stage(2)
        # NOTE: kept as in the original pipeline: `aggressive` only widens tuning here and does not switch
        # to the XGBoost/CatBoost stack (see the first call above, which only decides the preprocessing).
        model = ModelSelectionEngine.get_model_candidate(
            n_samples, n_features, is_sparse=False, is_regression=is_regression)
        model_name = type(model).__name__
        unified = ModelSelectionEngine.create_unified_pipeline(preprocessor, model)
        param_grid = ModelSelectionEngine.get_param_grid(model)

        # ── 4. Train + tune ──────────────────────────────────────────────────
        on_stage(3)
        target_mapping = None
        if not is_regression and (y.dtype == object or str(y.dtype) in ("category", "str", "string")):
            le = LabelEncoder()
            y = pd.Series(le.fit_transform(y), index=y.index)
            target_mapping = {str(i): str(c) for i, c in enumerate(le.classes_)}

        n_test_est = int(max(1, 0.2 * n_samples))
        use_stratify = ((not is_regression) and y.nunique() > 1 and n_test_est >= y.nunique()
                        and y.nunique() <= max(50, 0.1 * n_samples))
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.2, random_state=42, stratify=y if use_stratify else None)
        tuned = HyperparameterTuner.tune(unified, param_grid, X_train, y_train,
                                         is_regression=is_regression, aggressive=aggressive)

        # ── 5. Evaluate ──────────────────────────────────────────────────────
        on_stage(4)
        eval_results = EvaluationEngine.evaluate_model(tuned, X_test, y_test)
        metrics, plots = eval_results["metrics"], eval_results["plots"]
        if target_mapping and plots.get("type") == "confusion_matrix":  # show "No"/"Yes", not the encoded 0/1
            plots["labels"] = [target_mapping.get(str(label), label) for label in plots["labels"]]
        explainer = EvaluationEngine.generate_shap_report(tuned, X_train, is_tree_model=is_tree)
        feature_importance = _feature_importance(tuned, explainer, X_train)
        decision_data, decision_reason, class_labels = build_decision_data(
            tuned, X_test, y_test, is_regression, target_mapping)

        # ── 6. Save as a new version ─────────────────────────────────────────
        on_stage(5)
        metadata = {
            "features": feature_schema,
            "task_type": task_type,
            "target_col": target_col,
            "model_name": model_name,
            "n_samples": n_samples,
            "n_features": n_features,
            "target_mapping": target_mapping,
            "class_labels": class_labels,
            "model_id": model_id,
            "version_id": version_id,
            "cleaning": recipe,
        }
        joblib.dump(tuned, vdir / "pipeline.joblib", compress=ARTIFACT_COMPRESSION)
        if explainer is not None:
            joblib.dump(explainer, vdir / "explainer.joblib", compress=ARTIFACT_COMPRESSION)
        (vdir / "metadata.json").write_text(json.dumps(metadata, default=json_default), encoding="utf-8")
        (vdir / "cleaned.csv").write_text(cleaned_csv, encoding="utf-8")
        if decision_data is not None:
            np.savez_compressed(vdir / "holdout.npz", y_idx=decision_data["y_idx"], proba=decision_data["proba"])
        try:
            DriftDetector(vdir).calculate_baselines(X_train)
        except Exception as ex:
            logger.warning(f"Could not compute drift baselines (non-fatal): {ex}")

        elapsed = round(time.time() - t_start, 1)
        result = {
            "model_id": model_id,
            "version_id": version_id,
            "model_name": model_name,
            "task_type": task_type,
            "metrics": metrics,
            "plots": plots,
            "training_time_sec": elapsed,
            "feature_importance": feature_importance,
            "n_samples": n_samples,
            "n_features": n_features,
            "aggressive": aggressive,
            "decision_supported": decision_data is not None,
            "decision_reason": decision_reason,
            "class_labels": class_labels,
            "target_col": target_col,
            "excluded_columns": excluded,
            "data_health": data_health,
            "cleaning": changes,
            "file_notes": list(params.get("file_notes") or []),
            "suggestions": (EvaluationEngine.generate_failure_analysis(df_raw, target_col, metrics)
                            if aggressive and (metrics.get("F1_Score") or 1) < 0.85 and (metrics.get("R2_Score") or 1) < 0.85
                            else []),
        }
        result = json.loads(json.dumps(result, default=json_default))

        store.publish_version_dir(owner_id, model_id, version_id)  # durable before the registry points at it
        if existing is None:
            name = (params.get("name") or "").strip() or f"{target_col} model"
            store.create_model(owner_id, name, task_type, target_col, model_id=model_id)
        version = store.add_version(owner_id, model_id, version_id, job_id, model_name, metrics, {
            "n_samples": n_samples, "n_features": n_features, "training_time_sec": elapsed,
            "aggressive": aggressive, "decision_supported": decision_data is not None,
        }, activate=activate)
        if version is None:
            raise TrainingError("The model was deleted while this version was training.")
        result["version_no"] = version["version_no"]
        return result
    except BaseException:
        store.discard_version_dir(owner_id, model_id, version_id)  # never leave a half-written version behind
        raise


def _feature_importance(pipeline, explainer, X_train) -> Dict[str, float]:
    try:
        pre = pipeline.named_steps["preprocessor"]
        feat_names = list(pre.get_feature_names_out())
        # Sampled explanations cost far more per row than tree or linear ones.
        rows = 50 if isinstance(explainer, SampledExplainer) else 200
        X_tr = pre.transform(X_train.head(min(rows, len(X_train))))
        if hasattr(X_tr, "toarray"):
            X_tr = X_tr.toarray()
        if explainer is None:
            return {}
        raw = explainer.shap_values(X_tr)
        if isinstance(raw, list):
            arr = np.abs(raw[-1])
        elif raw.ndim == 3:
            arr = np.abs(raw[:, :, -1])
        else:
            arr = np.abs(raw)
        mean_abs = arr.mean(axis=0)
        if len(mean_abs) != len(feat_names):
            return {}
        imp = {feat_names[i]: float(mean_abs[i]) for i in range(len(feat_names))}
        return dict(sorted(imp.items(), key=lambda kv: kv[1], reverse=True)[:12])
    except Exception as ex:
        logger.warning(f"Feature importance extraction failed (non-fatal): {ex}")
        return {}
