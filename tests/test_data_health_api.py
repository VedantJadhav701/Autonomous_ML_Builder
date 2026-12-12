import json

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(scope="module")
def leaky_csv(workdir):
    rng = np.random.default_rng(5)
    n = 400
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    y = (x1 + 0.5 * x2 + rng.normal(0, 0.8, n) > 0).astype(int)
    df = pd.DataFrame({"x1": x1, "x2": x2, "city": rng.choice(["n", "s"], n),
                       "recovery_amount": y * 500.0 + rng.normal(0, 1, n), "default": y})
    p = workdir / "leaky.csv"
    df.to_csv(p, index=False)
    return p


def _post(client, path, headers, **form):
    with open(path, "rb") as f:
        return client.post("/data-health", files={"file": ("d.csv", f, "text/csv")}, data=form, headers=headers)


def test_requires_sign_in(client, leaky_csv):
    assert _post(client, leaky_csv, {}, target_column="default").status_code == 401


def test_reports_leakage_with_a_fix(client, alice, leaky_csv):
    r = _post(client, leaky_csv, alice, target_column="default")
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["status"] == "critical" and rep["suggested_exclusions"] == ["recovery_amount"]
    leak = next(f for f in rep["findings"] if f["id"] == "leakage")
    assert leak["column"] == "recovery_amount" and leak["exclude_columns"] == ["recovery_amount"]
    fixed = _post(client, leaky_csv, alice, target_column="default", exclude_columns=json.dumps(["recovery_amount"])).json()
    assert not any(f["id"] == "leakage" for f in fixed["findings"])


def test_bad_requests_are_rejected_cleanly(client, alice, leaky_csv):
    assert _post(client, leaky_csv, alice, target_column="default", exclude_columns="not json").status_code == 400
    assert _post(client, leaky_csv, alice, target_column="default", exclude_columns='{"a":1}').status_code == 400
    assert _post(client, leaky_csv, alice, target_column="default", exclude_columns="[1,2]").status_code == 400
    r = client.post("/data-health", files={"file": ("d.docx", b"a,b\n1,2", "application/octet-stream")}, data={"target_column": "b"}, headers=alice)
    assert r.status_code == 400
    r = client.post("/data-health", files={"file": ("d.csv", b"   ", "text/csv")}, data={"target_column": "b"}, headers=alice)
    assert r.status_code == 400
    assert _post(client, leaky_csv, alice, target_column="nope").json()["status"] == "critical"


def test_training_reports_health_and_honours_exclusions(client, train, alice, leaky_csv):
    j = train(leaky_csv, "default", alice, name="Leaky as uploaded")
    res = client.get(f"/results/{j}", headers=alice).json()
    assert res["data_health"]["status"] == "critical" and res["excluded_columns"] == []

    j2 = train(leaky_csv, "default", alice, name="Leak removed", exclude_columns=json.dumps(["recovery_amount", "default", "ghost"]))
    res2 = client.get(f"/results/{j2}", headers=alice).json()
    assert res2["excluded_columns"] == ["recovery_amount"]            # target and unknown names are never "excluded"
    assert not any(f["id"] == "leakage" for f in res2["data_health"]["findings"])
    meta = client.get("/metadata", headers=alice, params={"model_id": res2["model_id"]}).json()
    assert "recovery_amount" not in json.dumps(meta["features"]) and "x1" in json.dumps(meta["features"])
    # honest numbers: with the leak gone, the metric is far from perfect, with it, it's near perfect
    assert res["metrics"]["F1_Score"] > res2["metrics"]["F1_Score"] + 0.05
    # the model works without the removed column
    p = client.post("/predict", headers=alice, params={"model_id": res2["model_id"]}, json={"data": [{"x1": 1, "x2": 0, "city": "n"}]})
    assert p.status_code == 200, p.text


def test_train_rejects_malformed_exclusions(client, alice, leaky_csv):
    with open(leaky_csv, "rb") as f:
        r = client.post("/train", files={"file": ("d.csv", f, "text/csv")},
                        data={"target_column": "default", "exclude_columns": "oops"}, headers=alice)
    assert r.status_code == 400
