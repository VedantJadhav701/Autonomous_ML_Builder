import threading
import uuid

import pytest

from src.store import API_KEY_PREFIX, Store, hash_key

A, B = "user-a", "user-b"


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / "data")


def _model(store, owner=A, name="m"):
    return store.create_model(owner, name, "classification", "y")


def _version(store, model, owner=A, activate=True):
    vid = str(uuid.uuid4())
    store.version_dir(owner, model["id"], vid, create=True)
    return store.add_version(owner, model["id"], vid, None, "RandomForest", {"F1_Score": 0.9}, {"n": 10}, activate=activate)


def test_models_are_isolated_between_owners(store):
    m = _model(store)
    assert store.get_model(A, m["id"])["name"] == "m"
    assert store.get_model(B, m["id"]) is None
    assert store.list_models(B) == []
    assert store.delete_model(B, m["id"]) is False
    assert store.get_model(A, m["id"]) is not None
    # Another owner cannot attach versions, keys or activate versions on it
    assert store.add_version(B, m["id"], str(uuid.uuid4()), None, "x", {}, {}) is None
    assert store.create_api_key(B, m["id"], "k") is None
    v = _version(store, m)
    assert store.get_version(B, v["id"]) is None
    assert store.activate_version(B, m["id"], v["id"]) is False
    assert store.set_policy(B, v["id"], {"t": 1}) is False


def test_version_numbers_and_activation(store):
    m = _model(store)
    v1, v2 = _version(store, m), _version(store, m)
    assert (v1["version_no"], v2["version_no"]) == (1, 2)
    assert store.active_version(A, m["id"])["id"] == v2["id"]  # newest is active
    assert store.activate_version(A, m["id"], v1["id"]) is True  # rollback
    assert store.active_version(A, m["id"])["id"] == v1["id"]
    v3 = _version(store, m, activate=False)
    assert v3["version_no"] == 3 and store.active_version(A, m["id"])["id"] == v1["id"]
    assert [v["version_no"] for v in store.list_versions(A, m["id"])] == [3, 2, 1]
    # A version of a different model can't be activated here
    other = _model(store, name="other")
    ov = _version(store, other)
    assert store.activate_version(A, m["id"], ov["id"]) is False
    assert store.active_version(A, m["id"])["id"] == v1["id"]


def test_concurrent_versions_get_unique_numbers(store):
    m = _model(store)
    out, errors = [], []

    def work():
        try:
            out.append(_version(store, m)["version_no"])
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert sorted(out) == list(range(1, 13))


def test_policy_belongs_to_version(store):
    m = _model(store)
    v1, v2 = _version(store, m), _version(store, m)
    assert store.set_policy(A, v1["id"], {"threshold": 0.3}) is True
    assert store.get_version(A, v1["id"])["policy"] == {"threshold": 0.3}
    assert store.get_version(A, v2["id"])["policy"] is None


def test_latest_servable_model(store):
    assert store.latest_servable_model(A) is None
    m1 = _model(store, name="one")
    assert store.latest_servable_model(A) is None  # no active version yet
    _version(store, m1)
    m2 = _model(store, name="two")
    _version(store, m2)
    assert store.latest_servable_model(A)["id"] == m2["id"]
    _version(store, m1)  # touching m1 makes it the most recent
    assert store.latest_servable_model(A)["id"] == m1["id"]
    assert store.latest_servable_model(B) is None


def test_job_lifecycle_and_claim_is_exclusive(store):
    jid = store.create_job(A, {"target": "y"})
    assert store.get_job(B, jid) is None
    job = store.get_job(A, jid)
    assert job["status"] == "queued" and job["params"] == {"target": "y"}
    assert store.count_active_jobs(A) == 1 and store.count_active_jobs(B) == 0

    wins = []
    threads = [threading.Thread(target=lambda: wins.append(store.claim_job(jid))) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wins.count(True) == 1

    store.update_job(jid, status="done", progress=100, result_json='{"ok": true}', finished_at=1.0)
    j = store.get_job(A, jid)
    assert j["result"] == {"ok": True} and store.count_active_jobs(A) == 0
    with pytest.raises(ValueError):
        store.update_job(jid, owner_id="evil")


def test_jobs_with_status(store):
    q = store.create_job(A, {})
    r = store.create_job(B, {})
    store.claim_job(r)
    assert [j["id"] for j in store.jobs_with_status(("queued",))] == [q]
    assert [j["id"] for j in store.jobs_with_status(("running",))] == [r]
    assert len(store.jobs_with_status(("queued", "running"))) == 2


def test_share_tokens(store):
    jid = store.create_job(A, {})
    assert store.create_share_token(A, jid) is None  # not finished
    store.update_job(jid, status="done", result_json='{"m": 1}')
    assert store.create_share_token(B, jid) is None  # not the owner
    tok = store.create_share_token(A, jid)
    assert tok and store.create_share_token(A, jid) == tok  # idempotent
    assert store.get_shared_result(tok)["result"] == {"m": 1}
    assert store.get_shared_result("wrong") is None and store.get_shared_result("") is None
    assert store.revoke_share_token(B, jid) is False and store.get_shared_result(tok) is not None
    assert store.revoke_share_token(A, jid) is True and store.get_shared_result(tok) is None


def test_api_keys(store):
    m = _model(store)
    rec, plain = store.create_api_key(A, m["id"], "prod")
    assert plain.startswith(API_KEY_PREFIX) and len(plain) > 40
    assert "key_hash" not in rec and plain not in str(rec)
    # Plaintext is never stored; only its hash
    with store._conn() as c:
        stored = c.execute("SELECT key_hash FROM api_keys").fetchone()[0]
    assert stored == hash_key(plain) and stored != plain

    found = store.find_api_key(plain)
    assert found["owner_id"] == A and found["model_id"] == m["id"]
    assert store.find_api_key(plain + "x") is None
    assert store.find_api_key("not-a-key") is None
    assert store.find_api_key(API_KEY_PREFIX + "z" * 500) is None

    assert [k["id"] for k in store.list_api_keys(A, m["id"])] == [rec["id"]]
    assert store.list_api_keys(B, m["id"]) == []
    assert store.revoke_api_key(B, rec["id"]) is False
    assert store.find_api_key(plain) is not None
    assert store.revoke_api_key(A, rec["id"]) is True
    assert store.find_api_key(plain) is None
    assert store.list_api_keys(A, m["id"]) == []  # revoked keys disappear from the list
    assert store.revoke_api_key(A, rec["id"]) is False  # already revoked


def test_delete_model_cascades_and_removes_files(store):
    m = _model(store)
    v = _version(store, m)
    (store.version_dir(A, m["id"], v["id"]) / "pipeline.joblib").write_bytes(b"x")
    store.create_api_key(A, m["id"], "k")
    jid = store.create_job(A, {}, model_id=m["id"])
    keep = _model(store, name="keep")
    assert store.delete_model(A, m["id"]) is True
    assert store.get_model(A, m["id"]) is None
    assert store.get_version(A, v["id"]) is None
    assert store.list_api_keys(A, m["id"]) == []
    assert store.get_job(A, jid) is None
    assert not store.version_dir(A, m["id"], v["id"]).exists()
    assert store.get_model(A, keep["id"]) is not None


def test_paths_never_use_raw_user_input(store, tmp_path):
    evil_owner = "../../etc/passwd"
    m = store.create_model(evil_owner, "x", "classification", "y")
    p = store.version_dir(evil_owner, m["id"], str(uuid.uuid4()), create=True)
    assert str(p).startswith(str(store.artifact_root))
    assert ".." not in p.relative_to(store.artifact_root).parts
    with pytest.raises(ValueError):
        store.version_dir(A, "../escape", str(uuid.uuid4()))
    with pytest.raises(ValueError):
        store.upload_path("../../x")


def test_data_survives_reopening(tmp_path):
    s1 = Store(tmp_path / "d")
    m = _model(s1)
    v = _version(s1, m)
    s2 = Store(tmp_path / "d")  # simulates a process restart
    assert s2.get_model(A, m["id"])["active_version_id"] == v["id"]


def test_stuck_jobs_stop_counting_after_max_age(store):
    jid = store.create_job(A, {})
    assert store.count_active_jobs(A) == 1
    assert store.count_active_jobs(A, max_age_sec=-1) == 0  # older than the cutoff = treated as stuck
    store.update_job(jid, status="failed")
    assert store.count_active_jobs(A) == 0
