"""Two customers share one server. Neither may see, change or use the other's anything."""
import json
import time
import uuid

import pytest

ROW = {"x1": 0.5, "x2": 0.1, "city": "north"}


def _everything_404(client, headers, job, model, version):
    """Every owner-scoped endpoint must answer 404 for someone else's ids (never 403, never data)."""
    calls = [
        ("get", f"/status/{job}", None),
        ("get", f"/results/{job}", None),
        ("post", f"/jobs/{job}/share", None),
        ("delete", f"/jobs/{job}/share", None),
        ("get", f"/download-model/{job}", None),
        ("get", f"/download-clean-data/{job}", None),
        ("get", f"/models/{model}", None),
        ("post", f"/models/{model}/activate", {"version_id": version}),
        ("get", f"/models/{model}/keys", None),
        ("post", f"/models/{model}/keys", {"name": "steal"}),
        ("delete", f"/models/{model}", None),
        ("post", "/decision/simulate", {"job_id": job, "event_class": "yes", "value_tp": 1, "cost_fp": 1}),
        ("post", "/decision/policy", {"job_id": job, "event_class": "yes", "threshold": 0.5, "value_tp": 1, "cost_fp": 1}),
    ]
    for method, url, body in calls:
        r = getattr(client, method)(url, headers=headers, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (method, url, r.status_code, r.text[:200])


def test_other_user_gets_404_everywhere(client, alice_churn, bob_churn, bob):
    _everything_404(client, bob, alice_churn["job"], alice_churn["model"], alice_churn["version"])


def test_predictions_go_to_the_callers_own_model(client, alice_churn, bob_churn, alice, bob):
    # Without model_id each user is served THEIR latest model, never the other's.
    ra = client.post("/predict", headers=alice, json={"data": [ROW]}).json()
    rb = client.post("/predict", headers=bob, json={"data": [ROW]}).json()
    alice_models = {m["id"] for m in client.get("/models", headers=alice).json()["models"]}
    assert ra["model_id"] in alice_models and rb["model_id"] == bob_churn["model"]
    assert rb["model_id"] not in alice_models
    # Bob cannot pick Alice's model, and /metadata respects that too
    for method, url in (("post", "/predict"), ("post", "/explain"), ("get", "/metadata")):
        kwargs = {"json": {"data": [ROW]}} if method == "post" else {}
        r = getattr(client, method)(url, headers=bob, params={"model_id": alice_churn["model"]}, **kwargs)
        assert r.status_code == 404, (url, r.status_code)


def test_model_lists_are_private(client, alice_churn, bob_churn, alice, bob):
    a_ids = {m["id"] for m in client.get("/models", headers=alice).json()["models"]}
    b_ids = {m["id"] for m in client.get("/models", headers=bob).json()["models"]}
    assert alice_churn["model"] in a_ids and bob_churn["model"] in b_ids
    assert a_ids.isdisjoint(b_ids)


def test_user_with_no_models_gets_503_not_someone_elses(client, main, alice_churn):
    from tests.conftest import make_token
    carol = {"Authorization": f"Bearer {make_token('carol')}"}
    assert client.post("/predict", headers=carol, json={"data": [ROW]}).status_code == 503
    assert client.get("/metadata", headers=carol).json() == {"available": False}
    assert client.get("/alerts", headers=carol).json() == {"alerts": []}
    assert client.get("/models", headers=carol).json() == {"models": []}


def test_unauthenticated_and_bad_tokens(client, alice_churn):
    for method, url in (("get", "/models"), ("get", f"/results/{alice_churn['job']}"), ("post", "/predict"),
                        ("get", "/metadata"), ("get", "/alerts"), ("post", "/train")):
        assert getattr(client, method)(url).status_code == 401, url
    bad = {"Authorization": "Bearer not.a.token"}
    assert client.get("/models", headers=bad).status_code == 401
    from tests.conftest import make_token
    expired = {"Authorization": f"Bearer {make_token('alice', exp_in=-5)}"}
    assert client.get("/models", headers=expired).status_code == 401
    # health and root stay public; health shows no model details without sign-in
    assert client.get("/").status_code == 200
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["pipeline_loaded"] is False and h["model_name"] is None


def test_health_shows_the_callers_model(client, alice_churn, bob_churn, alice):
    h = client.get("/health", headers=alice).json()
    assert h["pipeline_loaded"] is True and h["explainer_loaded"] is True and h["model_name"]


def test_api_key_is_scoped_to_one_model(client, alice, alice_churn, alice_credit, bob):
    r = client.post(f"/models/{alice_churn['model']}/keys", headers=alice, json={"name": "prod"})
    assert r.status_code == 200
    key, key_id = r.json()["key"], r.json()["id"]
    assert key.startswith("ask_") and "key_hash" not in r.json()
    kh = {"X-API-Key": key}

    # can predict/decide/explain/feedback on its own model, with or without naming it
    assert client.post("/predict", headers=kh, json={"data": [ROW]}).json()["model_id"] == alice_churn["model"]
    assert client.post("/predict", headers=kh, params={"model_id": alice_churn["model"]}, json={"data": [ROW]}).status_code == 200
    assert client.post("/explain", headers=kh, json={"data": [ROW]}).status_code == 200
    assert client.get("/metadata", headers=kh).json()["model_id"] == alice_churn["model"]

    # ...but never another model, even the same owner's
    assert client.post("/predict", headers=kh, params={"model_id": alice_credit["model"]}, json={"data": [ROW]}).status_code == 404
    # ...and nothing else: no management, training, downloads or reports
    for method, url in (("get", "/models"), ("get", f"/models/{alice_churn['model']}"),
                        ("post", f"/models/{alice_churn['model']}/keys"), ("get", f"/results/{alice_churn['job']}"),
                        ("post", "/train"), ("delete", f"/models/{alice_churn['model']}"),
                        ("get", f"/download-model/{alice_churn['job']}")):
        assert getattr(client, method)(url, headers=kh).status_code == 401, url

    # the key is listed without its secret; another user can neither see nor revoke it
    listed = client.get(f"/models/{alice_churn['model']}/keys", headers=alice).json()["keys"]
    assert [k["id"] for k in listed] == [key_id] and key not in json.dumps(listed)
    assert client.delete(f"/keys/{key_id}", headers=bob).status_code == 404
    assert client.post("/predict", headers=kh, json={"data": [ROW]}).status_code == 200

    # revoke -> immediately dead
    assert client.delete(f"/keys/{key_id}", headers=alice).status_code == 200
    assert client.post("/predict", headers=kh, json={"data": [ROW]}).status_code == 401
    assert client.get(f"/models/{alice_churn['model']}/keys", headers=alice).json()["keys"] == []
    assert client.delete(f"/keys/{key_id}", headers=alice).status_code == 404


def test_api_key_dies_with_its_model(client, main, alice):
    mid = _fake_model(main, "alice")
    key = client.post(f"/models/{mid}/keys", headers=alice, json={"name": "k"}).json()["key"]
    assert client.delete(f"/models/{mid}", headers=alice).status_code == 200
    assert client.post("/predict", headers={"X-API-Key": key}, json={"data": [ROW]}).status_code == 401


def _fake_model(main, owner):
    """A registry-only model with dummy files (for tests that never run inference)."""
    m = main.STORE.create_model(owner, "fake", "classification", "y")
    vid = str(uuid.uuid4())
    vdir = main.STORE.version_dir(owner, m["id"], vid, create=True)
    (vdir / "pipeline.joblib").write_bytes(b"x")
    main.STORE.add_version(owner, m["id"], vid, None, "Fake", {}, {})
    return m["id"]


def test_delete_model_removes_files_and_stops_serving(client, main, alice, bob):
    mid = _fake_model(main, "alice")
    vid = client.get(f"/models/{mid}", headers=alice).json()["versions"][0]["id"]
    vdir = main.STORE.version_dir("alice", mid, vid)
    assert vdir.exists()
    assert client.delete(f"/models/{mid}", headers=bob).status_code == 404 and vdir.exists()
    assert client.delete(f"/models/{mid}", headers=alice).status_code == 200
    assert not vdir.exists()
    assert client.get(f"/models/{mid}", headers=alice).status_code == 404


def test_share_links(client, alice_churn, alice, bob):
    job = alice_churn["job"]
    assert client.get("/public/report/nonsense").status_code == 404
    token = client.post(f"/jobs/{job}/share", headers=alice).json()["token"]
    assert client.post(f"/jobs/{job}/share", headers=alice).json()["token"] == token  # idempotent
    pub = client.get(f"/public/report/{token}")  # no auth header
    assert pub.status_code == 200 and pub.json()["model_id"] == alice_churn["model"]
    assert client.delete(f"/jobs/{job}/share", headers=bob).status_code == 404
    assert client.get(f"/public/report/{token}").status_code == 200  # bob could not revoke it
    assert client.delete(f"/jobs/{job}/share", headers=alice).status_code == 200
    assert client.get(f"/public/report/{token}").status_code == 404


def test_cannot_share_unfinished_job(client, main, alice):
    jid = main.STORE.create_job("alice", {})
    main.STORE.update_job(jid, status="running")
    assert client.post(f"/jobs/{jid}/share", headers=alice).status_code == 400
    main.STORE.update_job(jid, status="failed")


def test_feedback_cannot_cross_tenants(client, alice_churn, bob_churn, alice, bob):
    ra = client.post("/predict", headers=alice, params={"model_id": alice_churn["model"]}, json={"data": [ROW]}).json()
    rid = ra["request_ids"][0]
    out = client.post("/feedback", headers=bob, params={"model_id": bob_churn["model"]},
                      json={"request_ids": [rid], "truths": ["yes"]}).json()
    assert out["resolved"] == 0  # Bob's feedback can't resolve Alice's prediction id
    out = client.post("/feedback", headers=alice, params={"model_id": alice_churn["model"]},
                      json={"request_ids": [rid], "truths": ["yes"]}).json()
    assert out["resolved"] == 1


def test_limits(client, main, train, datasets, alice, monkeypatch):
    # too many active jobs
    from tests.conftest import make_token
    dave = {"Authorization": f"Bearer {make_token('dave')}"}
    for _ in range(main.MAX_ACTIVE_JOBS_PER_OWNER):
        main.STORE.create_job("dave", {})
    path, target = datasets["binary_str"]
    with open(path, "rb") as f:
        r = client.post("/train", files={"file": ("a.csv", f, "text/csv")}, data={"target_column": target}, headers=dave)
    assert r.status_code == 429
    # model limit
    monkeypatch.setattr(main, "MAX_MODELS_PER_OWNER", 0)
    with open(path, "rb") as f:
        r = client.post("/train", files={"file": ("a.csv", f, "text/csv")}, data={"target_column": target}, headers=alice)
    assert r.status_code == 409
    monkeypatch.undo()
    # oversize upload, wrong type, empty file, bad task type
    big = b"a,b\n" + b"1,2\n" * (2 * 1024 * 1024)
    r = client.post("/train", files={"file": ("a.csv", big, "text/csv")}, data={"target_column": "a"}, headers=alice)
    assert r.status_code == 413
    r = client.post("/train", files={"file": ("a.docx", b"a,b\n1,2\n", "application/octet-stream")}, data={"target_column": "a"}, headers=alice)
    assert r.status_code == 400
    r = client.post("/train", files={"file": ("a.csv", b"  \n", "text/csv")}, data={"target_column": "a"}, headers=alice)
    assert r.status_code == 400
    r = client.post("/train", files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")},
                    data={"target_column": "a", "task_type": "weird"}, headers=alice)
    assert r.status_code == 400
    # unknown model_id on train
    r = client.post("/train", files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")},
                    data={"target_column": "a", "model_id": str(uuid.uuid4())}, headers=alice)
    assert r.status_code == 404


def test_disabled_auth_mode_is_single_local_user(client, main, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "disabled")
    assert client.get("/models").status_code == 200
    mid = _fake_model(main, "local-dev")
    assert mid in {m["id"] for m in client.get("/models").json()["models"]}
    # a real signed-in user still cannot see local-dev's models
    from tests.conftest import make_token
    eve = {"Authorization": f"Bearer {make_token('eve')}"}
    monkeypatch.undo()  # back to auth required
    assert mid not in {m["id"] for m in client.get("/models", headers=eve).json()["models"]}
    assert client.get("/models").status_code == 401
