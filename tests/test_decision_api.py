import json

import numpy as np
import pandas as pd
import pytest

from src.serving import load_holdout

CREDIT_COSTS = {"value_tp": 0, "value_tn": 5000, "cost_fp": 0, "cost_fn": 50000, "volume": 1000}


def _sim(client, headers, job_id, event_class="1", **costs):
    return client.post("/decision/simulate", headers=headers,
                       json={"job_id": job_id, "event_class": event_class, **(costs or CREDIT_COSTS)})


def test_binary_credit_end_to_end(client, main, datasets, alice, alice_credit):
    job, model, version = alice_credit["job"], alice_credit["model"], alice_credit["version"]
    res = alice_credit["result"]
    assert res["decision_supported"] is True and res["decision_reason"] is None
    assert res["class_labels"] == ["0", "1"] and res["version_no"] == 1

    sim = _sim(client, alice, job).json()
    assert sim["event_class"] == "1" and len(sim["curve"]) == 101 and sim["n_holdout"] == 60

    # Independent recomputation of the default (0.5) policy from the stored holdout data
    h = load_holdout(main.STORE.version_dir("alice", model, version))
    y, p = h["y_idx"] == 1, h["proba"][:, 1]
    flag = p >= 0.5
    expected = ((~flag & ~y).sum() * 5000 - (~flag & y).sum() * 50000) / len(y) * 1000
    assert sim["default"]["value_per_period"] == pytest.approx(expected)

    best = sim["optimal"]["value_per_period"]
    assert best >= sim["default"]["value_per_period"] - 1e-6
    assert all(best >= b["value_per_period"] - 1e-6 for b in sim["baselines"].values())
    assert any("held-out cases" in w for w in sim["warnings"])

    t = sim["optimal"]["threshold"]
    r = client.post("/decision/policy", headers=alice,
                    json={"job_id": job, "event_class": "1", "threshold": t, **CREDIT_COSTS})
    assert r.status_code == 200, r.text
    assert r.json()["active"] is True and r.json()["live"] is True and r.json()["threshold"] == t

    pol = client.get("/decision/policy", headers=alice, params={"model_id": model}).json()
    assert pol["active"] is True and pol["event_index"] == 1 and pol["job_id"] == job
    assert main.STORE.get_version("alice", version)["policy"]["threshold"] == t  # persisted in the registry

    path, target = datasets["credit"]
    rows = pd.read_csv(path).drop(columns=[target]).head(25)
    payload = json.loads(rows.to_json(orient="records"))
    r = client.post("/decide", headers=alice, params={"model_id": model},
                    json={"data": payload, "request_ids": [f"r{i}" for i in range(25)]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["event_class"] == "1" and out["threshold"] == t
    probs = main.MODEL_CACHE.get("alice", main.STORE.get_version("alice", version)).pipeline.predict_proba(pd.DataFrame(payload))[:, 1]
    for i, item in enumerate(out["decisions"]):
        assert item["request_id"] == f"r{i}"
        assert item["event_probability"] == pytest.approx(probs[i])
        assert item["decision"] == ("act" if probs[i] >= t else "pass")


def test_simulate_input_validation(client, main, alice, alice_credit):
    job = alice_credit["job"]
    assert _sim(client, alice, "no-such-job").status_code == 404
    r = _sim(client, alice, job, event_class="7")
    assert r.status_code == 400 and "event_class" in r.json()["detail"]
    assert _sim(client, alice, job, value_tn=-1, cost_fn=1).status_code == 422
    assert _sim(client, alice, job, cost_fn=1, volume=0).status_code == 422
    r = _sim(client, alice, job, value_tp=0, value_tn=0, cost_fp=0, cost_fn=0)
    assert r.status_code == 400 and "non-zero" in r.json()["detail"]
    body = '{"job_id": "%s", "event_class": "1", "cost_fn": 1e400}' % job
    r = client.post("/decision/simulate", content=body, headers={**alice, "Content-Type": "application/json"})
    assert r.status_code == 422  # infinity can't be smuggled in via raw JSON
    r = client.post("/decision/policy", headers=alice,
                    json={"job_id": job, "event_class": "1", "threshold": 1.5, **CREDIT_COSTS})
    assert r.status_code == 422
    # A job that is not finished
    jid = main.STORE.create_job("alice", {})
    main.STORE.update_job(jid, status="running")
    r = _sim(client, alice, jid)
    main.STORE.update_job(jid, status="failed")  # don't leave an "active" job behind
    assert r.status_code == 400 and "not complete" in r.json()["detail"]


def test_string_labels(client, alice, alice_churn):
    res = alice_churn["result"]
    assert res["decision_supported"] is True and res["class_labels"] == ["no", "yes"]
    r = _sim(client, alice, alice_churn["job"], event_class="yes", value_tp=100, cost_fp=20, volume=500)
    assert r.status_code == 200, r.text
    assert r.json()["validated_value_per_period"] is not None
    assert _sim(client, alice, alice_churn["job"], event_class="no", value_tp=100, cost_fp=20).status_code == 200
    assert _sim(client, alice, alice_churn["job"], event_class="1", value_tp=100, cost_fp=20).status_code == 400


@pytest.mark.parametrize("name,needle", [("house", "number"), ("multi", "3 classes")])
def test_unsupported_tasks(client, train, datasets, alice, name, needle):
    path, target = datasets[name]
    job = train(path, target, alice)
    res = client.get(f"/results/{job}", headers=alice).json()
    assert res["decision_supported"] is False and needle in res["decision_reason"]
    r = _sim(client, alice, job, event_class="x")
    assert r.status_code == 400 and needle in r.json()["detail"]


def test_policy_belongs_to_version_not_model(client, train, datasets, alice):
    path, target = datasets["binary_str"]
    first = train(path, target, alice, name="policy model")
    model = client.get(f"/results/{first}", headers=alice).json()["model_id"]
    r = client.post("/decision/policy", headers=alice,
                    json={"job_id": first, "event_class": "yes", "threshold": 0.4, "value_tp": 10, "cost_fp": 3})
    assert r.status_code == 200 and r.json()["live"] is True
    assert client.post("/decide", headers=alice, params={"model_id": model},
                       json={"data": [{"x1": 2.0, "x2": 1.0, "city": "north"}]}).status_code == 200

    # A new version of the same model starts without a policy (it is a different model file)
    second = train(path, target, alice, model_id=model)
    r = client.post("/decide", headers=alice, params={"model_id": model},
                    json={"data": [{"x1": 2.0, "x2": 1.0, "city": "north"}]})
    assert r.status_code == 409
    assert client.get("/decision/policy", headers=alice, params={"model_id": model}).json() == {"active": False}

    # Applying the old version's policy while v2 is live is saved but reported as not live
    r = client.post("/decision/policy", headers=alice,
                    json={"job_id": first, "event_class": "yes", "threshold": 0.5, "value_tp": 10, "cost_fp": 3})
    assert r.status_code == 200 and r.json()["live"] is False

    r = client.post("/decision/policy", headers=alice,
                    json={"job_id": second, "event_class": "yes", "threshold": 0.5, "value_tp": 10, "cost_fp": 3})
    assert r.json()["live"] is True
    r = client.post("/decide", headers=alice, params={"model_id": model},
                    json={"data": [{"x1": 2.0, "x2": 1.0, "city": "north"}, {"x1": -2.0, "x2": -1.0, "city": "south"}]})
    assert r.status_code == 200, r.text
    d = r.json()["decisions"]
    assert d[0]["decision"] == "act" and d[1]["decision"] == "pass"
    assert d[0]["event_probability"] > d[1]["event_probability"]


def test_decide_bad_requests(client, alice, alice_churn):
    model = alice_churn["model"]
    client.post("/decision/policy", headers=alice,
                json={"job_id": alice_churn["job"], "event_class": "yes", "threshold": 0.5, "value_tp": 10})
    assert client.post("/decide", headers=alice, params={"model_id": model}, json={"data": []}).status_code == 400
    assert client.post("/decide", headers=alice, params={"model_id": model},
                       json={"data": [{"unrelated": 1}]}).status_code == 400  # missing columns: clean 400, never a 500
    too_many = [{"x1": 0.1, "x2": 0.2, "city": "north"}] * 1001
    assert client.post("/decide", headers=alice, params={"model_id": model}, json={"data": too_many}).status_code == 400


def test_existing_inference_endpoints_work(client, datasets, alice, alice_credit):
    model, job = alice_credit["model"], alice_credit["job"]
    rows = pd.read_csv(datasets["credit"][0]).drop(columns=["default"]).head(3)
    payload = json.loads(rows.to_json(orient="records"))
    r = client.post("/predict", headers=alice, params={"model_id": model}, json={"data": payload})
    assert r.status_code == 200 and len(r.json()["predictions"]) == 3
    assert r.json()["model_id"] == model and r.json()["version_id"] == alice_credit["version"]
    assert client.get(f"/download-model/{job}", headers=alice).status_code == 200
    assert client.get(f"/download-clean-data/{job}", headers=alice).status_code == 200
    meta = client.get("/metadata", headers=alice, params={"model_id": model}).json()
    assert meta["available"] is True and meta["task_type"] == "classification" and meta["model_id"] == model
    r = client.post("/explain", headers=alice, params={"model_id": model}, json={"data": payload[:1]})
    assert r.status_code == 200 and len(r.json()["explainability"]) == 1
