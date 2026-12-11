import json

import numpy as np
import pandas as pd
import pytest

CREDIT_COSTS = {"value_tp": 0, "value_tn": 5000, "cost_fp": 0, "cost_fn": 50000, "volume": 1000}


def _sim(client, job_id, event_class="1", **costs):
    return client.post("/decision/simulate",
                       json={"job_id": job_id, "event_class": event_class, **(costs or CREDIT_COSTS)})


def test_binary_credit_end_to_end(client, main, train, datasets, workdir):
    path, target = datasets["credit"]
    job = train(path, target)

    res = client.get(f"/results/{job}").json()
    assert res["decision_supported"] is True
    assert res["decision_reason"] is None
    assert res["class_labels"] == ["0", "1"]
    assert main.JOBS[job]["start_time"] > 0  # ETA bug fix: start_time survives job start

    r = _sim(client, job)
    assert r.status_code == 200, r.text
    sim = r.json()
    assert sim["event_class"] == "1"
    assert len(sim["curve"]) == 101
    assert sim["n_holdout"] == 60  # 20% of 300 rows

    # Independent recomputation of the default (0.5) policy from the stored holdout data
    d = main.JOBS[job]["decision_data"]
    y = d["y_true"] == d["classes"][1]
    p = d["proba"][:, 1]
    flag = p >= 0.5
    expected = ((~flag & ~y).sum() * 5000 - (~flag & y).sum() * 50000) / len(y) * 1000
    assert sim["default"]["value_per_period"] == pytest.approx(expected)

    # The optimum can't be worse than the default threshold or either no-model baseline
    best = sim["optimal"]["value_per_period"]
    assert best >= sim["default"]["value_per_period"] - 1e-6
    for b in sim["baselines"].values():
        assert best >= b["value_per_period"] - 1e-6
    assert sim["uplift_per_period"] >= 0
    assert any("held-out cases" in w for w in sim["warnings"])  # only 60 holdout rows

    # Apply the optimal policy
    t = sim["optimal"]["threshold"]
    r = client.post("/decision/policy", json={"job_id": job, "event_class": "1", "threshold": t, **CREDIT_COSTS})
    assert r.status_code == 200, r.text
    assert r.json()["active"] is True and r.json()["threshold"] == t

    pol = client.get("/decision/policy").json()
    assert pol["active"] is True and pol["event_index"] == 1 and pol["job_id"] == job
    on_disk = json.loads((workdir / "models" / "model_metadata.json").read_text())
    assert on_disk["decision_policy"]["threshold"] == t
    assert on_disk["target_col"] == "default"  # rest of metadata preserved

    # /decide agrees with the model's probabilities and the threshold
    rows = pd.read_csv(path).drop(columns=[target]).head(25)
    payload = json.loads(rows.to_json(orient="records"))
    r = client.post("/decide", json={"data": payload, "request_ids": [f"r{i}" for i in range(25)]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["event_class"] == "1" and out["threshold"] == t
    probs = main.PIPELINE.predict_proba(pd.DataFrame(payload))[:, 1]
    for i, item in enumerate(out["decisions"]):
        assert item["request_id"] == f"r{i}"
        assert item["event_probability"] == pytest.approx(probs[i])
        assert item["decision"] == ("act" if probs[i] >= t else "pass")


def test_simulate_input_validation(client, main, train, datasets):
    path, target = datasets["credit"]
    job = train(path, target)

    assert _sim(client, "no-such-job").status_code == 404
    r = _sim(client, job, event_class="7")
    assert r.status_code == 400 and "event_class" in r.json()["detail"]
    assert _sim(client, job, value_tn=-1, cost_fn=1).status_code == 422
    assert _sim(client, job, cost_fn=1, volume=0).status_code == 422
    r = _sim(client, job, value_tp=0, value_tn=0, cost_fp=0, cost_fn=0)
    assert r.status_code == 400 and "non-zero" in r.json()["detail"]
    # Infinity can't be smuggled in via raw JSON
    body = '{"job_id": "%s", "event_class": "1", "cost_fn": 1e400}' % job
    r = client.post("/decision/simulate", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    # Threshold must be within [0, 1]
    r = client.post("/decision/policy", json={"job_id": job, "event_class": "1", "threshold": 1.5, **CREDIT_COSTS})
    assert r.status_code == 422
    # Job that isn't finished
    main.JOBS["fake-running"] = {"status": "running"}
    r = _sim(client, "fake-running")
    assert r.status_code == 400 and "not complete" in r.json()["detail"]
    del main.JOBS["fake-running"]


def test_string_labels(client, train, datasets):
    path, target = datasets["binary_str"]
    job = train(path, target)
    res = client.get(f"/results/{job}").json()
    assert res["decision_supported"] is True
    assert res["class_labels"] == ["no", "yes"]
    r = _sim(client, job, event_class="yes", value_tp=100, cost_fp=20, volume=500)
    assert r.status_code == 200, r.text
    assert r.json()["validated_value_per_period"] is not None
    # Either class can be the event; numeric codes are not accepted as labels
    assert _sim(client, job, event_class="no", value_tp=100, cost_fp=20).status_code == 200
    assert _sim(client, job, event_class="1", value_tp=100, cost_fp=20).status_code == 400


@pytest.mark.parametrize("name,needle", [("house", "number"), ("multi", "3 classes")])
def test_unsupported_tasks(client, train, datasets, name, needle):
    path, target = datasets[name]
    job = train(path, target)
    res = client.get(f"/results/{job}").json()
    assert res["decision_supported"] is False
    assert needle in res["decision_reason"]
    r = _sim(client, job, event_class="x")
    assert r.status_code == 400 and needle in r.json()["detail"]


def test_stale_policy_rejected_after_retrain(client, train, datasets):
    path, target = datasets["credit"]
    old_job = train(path, target)
    r = client.post("/decision/policy", json={"job_id": old_job, "event_class": "1", "threshold": 0.4, **CREDIT_COSTS})
    assert r.status_code == 200

    new_job = train(*datasets["binary_str"])
    # A new model replaced the live one: its policy is gone and the old job can't be applied
    assert client.get("/decision/policy").json() == {"active": False}
    r = client.post("/decision/policy", json={"job_id": old_job, "event_class": "1", "threshold": 0.4, **CREDIT_COSTS})
    assert r.status_code == 409
    r = client.post("/decide", json={"data": [{"x1": 0.1, "x2": 0.2, "city": "north"}]})
    assert r.status_code == 409

    # The new model accepts a policy and decides on its own schema
    r = client.post("/decision/policy", json={"job_id": new_job, "event_class": "yes", "threshold": 0.5,
                                              "value_tp": 10, "cost_fp": 3})
    assert r.status_code == 200
    r = client.post("/decide", json={"data": [{"x1": 2.0, "x2": 1.0, "city": "north"},
                                              {"x1": -2.0, "x2": -1.0, "city": "south"}]})
    assert r.status_code == 200, r.text
    d = r.json()["decisions"]
    assert d[0]["decision"] == "act" and d[1]["decision"] == "pass"
    assert d[0]["event_probability"] > d[1]["event_probability"]


def test_decide_bad_requests(client, train, datasets):
    job = train(*datasets["binary_str"])
    assert client.post("/decision/policy", json={"job_id": job, "event_class": "yes", "threshold": 0.5,
                                                 "value_tp": 10}).status_code == 200
    assert client.post("/decide", json={"data": []}).status_code == 400
    # Missing feature columns -> clean 400, never a 500
    r = client.post("/decide", json={"data": [{"unrelated": 1}]})
    assert r.status_code == 400


def test_existing_endpoints_still_work(client, train, datasets):
    job = train(*datasets["credit"])
    assert client.get("/health").json()["pipeline_loaded"] is True
    rows = pd.read_csv(datasets["credit"][0]).drop(columns=["default"]).head(3)
    r = client.post("/predict", json={"data": json.loads(rows.to_json(orient="records"))})
    assert r.status_code == 200 and len(r.json()["predictions"]) == 3
    assert client.get(f"/download-model/{job}").status_code == 200
    meta = client.get("/metadata").json()
    assert meta["available"] is True and meta["task_type"] == "classification"
