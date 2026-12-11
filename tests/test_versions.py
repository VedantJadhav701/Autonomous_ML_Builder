import json

import pytest

ROW = {"x1": 0.5, "x2": 0.1, "city": "north"}


@pytest.fixture(scope="module")
def two_versions(client, train, datasets, alice):
    path, target = datasets["binary_str"]
    j1 = train(path, target, alice, name="Versioned")
    r1 = client.get(f"/results/{j1}", headers=alice).json()
    j2 = train(path, target, alice, model_id=r1["model_id"])
    r2 = client.get(f"/results/{j2}", headers=alice).json()
    return {"model": r1["model_id"], "v1": r1["version_id"], "v2": r2["version_id"], "j1": j1, "j2": j2, "r1": r1, "r2": r2}


def test_versions_are_numbered_and_newest_is_live(client, alice, two_versions):
    tv = two_versions
    assert tv["r1"]["version_no"] == 1 and tv["r2"]["version_no"] == 2 and tv["r2"]["model_id"] == tv["model"]
    m = client.get(f"/models/{tv['model']}", headers=alice).json()
    assert [v["version_no"] for v in m["versions"]] == [2, 1]
    assert m["active_version_id"] == tv["v2"] and m["name"] == "Versioned"
    assert [v["is_active"] for v in m["versions"]] == [True, False]
    assert all(v["metrics"] and v["summary"]["n_samples"] for v in m["versions"])
    r = client.post("/predict", headers=alice, params={"model_id": tv["model"]}, json={"data": [ROW]}).json()
    assert r["version_id"] == tv["v2"]


def test_rollback_and_roll_forward(client, alice, two_versions):
    tv = two_versions
    assert client.post(f"/models/{tv['model']}/activate", headers=alice, json={"version_id": tv["v1"]}).status_code == 200
    r = client.post("/predict", headers=alice, params={"model_id": tv["model"]}, json={"data": [ROW]}).json()
    assert r["version_id"] == tv["v1"]  # actually served by the rolled-back version
    assert client.get("/metadata", headers=alice, params={"model_id": tv["model"]}).json()["version_no"] == 1
    assert client.post(f"/models/{tv['model']}/activate", headers=alice, json={"version_id": tv["v2"]}).status_code == 200
    assert client.post("/predict", headers=alice, params={"model_id": tv["model"]}, json={"data": [ROW]}).json()["version_id"] == tv["v2"]


def test_activate_rejects_bad_versions(client, alice, two_versions, alice_credit):
    tv = two_versions
    url = f"/models/{tv['model']}/activate"
    assert client.post(url, headers=alice, json={"version_id": "nope"}).status_code == 404
    # a version that belongs to a different model must not be activatable here
    assert client.post(url, headers=alice, json={"version_id": alice_credit["version"]}).status_code == 404
    assert client.post(url, headers=alice, json={}).status_code == 422
    assert client.get(f"/models/{tv['model']}", headers=alice).json()["active_version_id"] == tv["v2"]


def test_train_without_activating_keeps_live_version(client, train, datasets, alice, two_versions):
    tv = two_versions
    path, target = datasets["binary_str"]
    j3 = train(path, target, alice, model_id=tv["model"], activate="false")
    r3 = client.get(f"/results/{j3}", headers=alice).json()
    m = client.get(f"/models/{tv['model']}", headers=alice).json()
    assert r3["version_no"] == 3 and m["active_version_id"] == tv["v2"]  # v3 saved but not live
    assert client.post(f"/models/{tv['model']}/activate", headers=alice, json={"version_id": r3["version_id"]}).status_code == 200
    client.post(f"/models/{tv['model']}/activate", headers=alice, json={"version_id": tv["v2"]})


def test_new_version_must_match_target_and_task(client, train, datasets, alice, two_versions, tmp_path):
    import numpy as np
    import pandas as pd
    tv = two_versions
    path, _ = datasets["binary_str"]
    # different target column -> clear failure, nothing saved
    job = train(path, "city", alice, expect="failed", model_id=tv["model"])
    assert "same target column" in client.get(f"/status/{job}", headers=alice).json()["error"]
    # same target name, but this data is a regression problem
    rng = np.random.default_rng(0)
    pd.DataFrame({"x1": rng.normal(size=120), "x2": rng.normal(size=120),
                  "churn": rng.normal(size=120) * 100.5}).to_csv(tmp_path / "num.csv", index=False)
    bad = train(tmp_path / "num.csv", "churn", alice, expect="failed", model_id=tv["model"])
    assert "classification model" in client.get(f"/status/{bad}", headers=alice).json()["error"]
    m = client.get(f"/models/{tv['model']}", headers=alice).json()
    assert m["active_version_id"] == tv["v2"] and len(m["versions"]) >= 2


def test_failed_jobs_leave_no_files(client, main, train, datasets, alice, tmp_path):
    before = sum(1 for _ in main.STORE.artifact_root.rglob("pipeline.joblib"))
    path, _ = datasets["binary_str"]
    job = train(path, "does_not_exist", alice, expect="failed")
    st = client.get(f"/status/{job}", headers=alice).json()
    assert "not found in CSV" in st["error"] and st["progress"] == -1
    assert sum(1 for _ in main.STORE.artifact_root.rglob("pipeline.joblib")) == before
    assert not main.STORE.upload_path(job).exists()  # upload is cleaned up
    # unreadable data fails cleanly, not with a stack trace
    bad = main.STORE.create_job("alice", {"target_column": "a"})
    main.STORE.upload_path(bad).write_bytes(b"\x00\x01\x02")
    main.JOB_MANAGER.submit(bad)
    import time
    for _ in range(60):
        j = main.STORE.get_job("alice", bad)
        if j["status"] in ("done", "failed"):
            break
        time.sleep(0.25)
    assert j["status"] == "failed" and j["error"]


def test_new_model_name_defaults(client, train, datasets, alice):
    path, target = datasets["binary_str"]
    job = train(path, target, alice)  # no name given
    mid = client.get(f"/results/{job}", headers=alice).json()["model_id"]
    assert client.get(f"/models/{mid}", headers=alice).json()["name"] == "churn model"


def test_status_reports_model_and_version(client, alice, two_versions):
    st = client.get(f"/status/{two_versions['j2']}", headers=alice).json()
    assert st["status"] == "done" and st["progress"] == 100 and st["total_steps"] == 6
    assert st["model_id"] == two_versions["model"] and st["version_id"] == two_versions["v2"]
    r = client.get(f"/results/{two_versions['j2']}", headers=alice).json()
    assert r["metrics"] and r["task_type"] == "classification" and r["training_time_sec"] > 0


def test_monitoring_per_version_end_to_end(client, alice, two_versions):
    """Predictions stage per version; feedback resolves them; drift state is readable."""
    tv = two_versions
    p = {"model_id": tv["model"]}
    ids = [f"m{i}" for i in range(40)]
    rows = [{"x1": 8.0 + i * 0.01, "x2": 6.0, "city": "north"} for i in range(40)]  # far outside training range
    r = client.post("/predict", headers=alice, params=p, json={"data": rows, "request_ids": ids})
    assert r.status_code == 200
    preds = r.json()["predictions"]
    out = client.post("/feedback", headers=alice, params=p, json={"request_ids": ids, "truths": preds}).json()
    assert out["resolved"] == 40 and out["metrics"]["accuracy"] == 1.0
    mon = client.get("/monitoring", headers=alice, params=p).json()
    assert mon["version_id"] == tv["v2"] and "x1" in mon["drift"]["drifted"]
    assert mon["live_performance"]["n"] == 40 and mon["training_metrics"]
    assert any(a["title"] == "Numerical Drift Alert" for a in mon["alerts"])
    assert client.get("/alerts", headers=alice, params=p).json()["alerts"]
    # mismatched feedback lengths are rejected
    assert client.post("/feedback", headers=alice, params=p, json={"request_ids": ["a"], "truths": []}).status_code == 400
