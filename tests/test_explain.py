"""Datasets of 1,000+ rows train a stacked ensemble; its predictions must still be explainable."""
import joblib
import numpy as np
import pandas as pd
import pytest
from tests.conftest import make_token
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor, StackingClassifier, StackingRegressor
from sklearn.linear_model import LogisticRegression, Ridge

from src.explain import SampledExplainer
from src.serving import ModelCache
from src.store import Store
from src.training import run_training

OWNER = "explain-owner"


def _data(n, seed=0):
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, 4))
    signal = 2.0 * X[:, 0] + 0.5 * X[:, 1]  # columns 2 and 3 are noise
    return X, signal + rng.normal(0, 0.5, n)


@pytest.mark.parametrize("task", ["classification", "regression"])
def test_contributions_add_up_to_the_models_own_output(task, tmp_path):
    X, signal = _data(400)
    if task == "classification":
        model = StackingClassifier([("rf", RandomForestClassifier(20, random_state=0))], LogisticRegression(), cv=3)
        model.fit(X, (signal > 0).astype(int))
        output = lambda M: model.predict_proba(M)[:, -1]
    else:
        model = StackingRegressor([("rf", RandomForestRegressor(20, random_state=0))], Ridge(), cv=3)
        model.fit(X, signal)
        output = model.predict
    explainer = SampledExplainer(model, X)
    values = explainer.shap_values(X[:5])

    assert values.shape == (5, 4)
    np.testing.assert_allclose(values.sum(axis=1), output(X[:5]) - output(explainer.background).mean(), atol=1e-6)
    strength = np.abs(values).mean(axis=0)
    assert strength[0] > strength[2] and strength[0] > strength[3]  # the real driver outranks the noise

    path = tmp_path / "explainer.joblib"
    joblib.dump(explainer, path)
    assert path.stat().st_size < 20_000  # the model is not stored a second time
    reloaded = joblib.load(path)
    with pytest.raises(RuntimeError):
        reloaded.shap_values(X[:1])
    np.testing.assert_allclose(reloaded.bind(model).shap_values(X[:5]), values)


def test_large_dataset_training_keeps_explanations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # training writes report files to the cwd
    X, signal = _data(1500)
    df = pd.DataFrame(X, columns=["income", "debt", "noise_a", "noise_b"])
    df["outcome"] = np.where(signal > 0, "yes", "no")
    store = Store(tmp_path / "data")
    job = store.create_job(OWNER, {"target_column": "outcome"})
    result = run_training(store, job, OWNER, df.to_csv(index=False).encode(),
                          {"target_column": "outcome", "name": "Large"}, lambda i: None)

    assert result["model_name"] == "StackingClassifier"
    importance = result["feature_importance"]
    assert importance and "income" in next(iter(importance))

    version = {"id": result["version_id"], "model_id": result["model_id"]}
    loaded = ModelCache(store).get(OWNER, version)  # what /explain uses
    Xt = loaded.pipeline.named_steps["preprocessor"].transform(df.drop(columns=["outcome"]).head(2))
    assert loaded.explainer.shap_values(Xt).shape == (2, len(loaded.pipeline.named_steps["preprocessor"].get_feature_names_out()))
    store.close()


def test_explain_endpoint_works_for_a_large_model(client, train, tmp_path):
    # Its own user: other tests rely on which model is the latest for the shared ones.
    user = {"Authorization": f"Bearer {make_token('explain-api-user')}"}
    X, signal = _data(1200, seed=5)
    df = pd.DataFrame(X, columns=["income", "debt", "noise_a", "noise_b"])
    df["outcome"] = np.where(signal > 0, "yes", "no")
    df.to_csv(tmp_path / "large.csv", index=False)
    job = train(tmp_path / "large.csv", "outcome", user, name="Large explain")
    result = client.get(f"/results/{job}", headers=user).json()
    assert result["feature_importance"]

    rows = [{"income": 2.0, "debt": 0.0, "noise_a": 0.0, "noise_b": 0.0},
            {"income": -2.0, "debt": 0.0, "noise_a": 0.0, "noise_b": 0.0}]
    r = client.post("/explain", headers=user, params={"model_id": result["model_id"]}, json={"data": rows})
    assert r.status_code == 200, r.text
    high, low = r.json()["explainability"]
    # A high income pushes towards "yes" (the last class), a low income away from it.
    assert high["num__income"] > 0 > low["num__income"]
