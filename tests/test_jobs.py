import json
import time

import pytest

from src.jobs import INTERRUPTED, JobManager
from src.store import Store
from src.training import TOTAL_STEPS, TrainingError

A = "owner-a"


def _wait(store, job_id, owner=A, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        j = store.get_job(owner, job_id)
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish: " + str(j))


def _queue(store, csv=b"a,b\n1,2\n"):
    jid = store.create_job(A, {"target_column": "b"})
    store.upload_path(jid).write_bytes(csv)
    return jid


def test_successful_job_records_result_and_cleans_upload(store):
    seen = {}

    def runner(st, job_id, owner, csv, params, on_stage):
        seen.update(owner=owner, csv=csv, params=params)
        for i in range(TOTAL_STEPS):
            on_stage(i)
        return {"model_id": "m", "version_id": "v", "metrics": {"F1_Score": 0.9}}

    mgr = JobManager(store, runner)
    jid = _queue(store)
    mgr.submit(jid)
    j = _wait(store, jid)
    assert j["status"] == "done" and j["progress"] == 100 and j["step"] == TOTAL_STEPS
    assert j["result"]["metrics"] == {"F1_Score": 0.9} and j["version_id"] == "v" and j["finished_at"]
    assert seen["owner"] == A and seen["csv"] == b"a,b\n1,2\n" and seen["params"] == {"target_column": "b"}
    assert not store.upload_path(jid).exists()
    mgr.shutdown(wait=True)


def test_failures_are_recorded_not_raised(store):
    def runner(st, job_id, owner, csv, params, on_stage):
        if params.get("mode") == "user":
            raise TrainingError("Your data is bad.")
        raise RuntimeError("boom")

    mgr = JobManager(store, runner)
    j1 = store.create_job(A, {"mode": "user"}); store.upload_path(j1).write_bytes(b"x")
    j2 = store.create_job(A, {"mode": "bug"}); store.upload_path(j2).write_bytes(b"x")
    mgr.submit(j1); mgr.submit(j2)
    a, b = _wait(store, j1), _wait(store, j2)
    assert a["status"] == "failed" and a["error"] == "Your data is bad." and a["progress"] == -1
    assert b["status"] == "failed" and "boom" in b["error"]
    # a crashing job doesn't kill the worker: the next job still runs
    mgr2 = JobManager(store, lambda *a, **k: {"model_id": "m", "version_id": "v"})
    j3 = _queue(store); mgr2.submit(j3)
    assert _wait(store, j3)["status"] == "done"
    mgr.shutdown(True); mgr2.shutdown(True)


def test_job_runs_exactly_once_even_if_submitted_twice(store):
    calls = []
    mgr = JobManager(store, lambda *a, **k: calls.append(1) or {"model_id": "m", "version_id": "v"}, max_workers=4)
    jid = _queue(store)
    for _ in range(5):
        mgr.submit(jid)
    _wait(store, jid)
    mgr.shutdown(wait=True)
    assert len(calls) == 1


def test_restart_recovery(tmp_path):
    """Simulates a crash: one job was mid-training, one was waiting, one waiting with a lost upload."""
    s1 = Store(tmp_path / "d")
    running = _queue(s1); s1.claim_job(running)
    s1.upload_path(running).write_bytes(b"leftover")
    queued = _queue(s1)
    orphan = s1.create_job(A, {"target_column": "b"})  # queued, but its upload never made it to disk
    done = s1.create_job(A, {}); s1.update_job(done, status="done", result_json='{"keep": 1}')

    s2 = Store(tmp_path / "d")  # fresh process, same disk
    ran = []
    mgr = JobManager(s2, lambda st, jid, owner, csv, params, on_stage: ran.append(jid) or {"model_id": "m", "version_id": "v"})
    assert mgr.recover() == {"failed": 2, "requeued": 1}

    r = s2.get_job(A, running)
    assert r["status"] == "failed" and r["error"] == INTERRUPTED
    assert not s2.upload_path(running).exists()
    o = s2.get_job(A, orphan)
    assert o["status"] == "failed" and "Upload was lost" in o["error"]
    assert _wait(s2, queued)["status"] == "done" and ran == [queued]  # the waiting job resumed and finished
    assert s2.get_job(A, done)["result"] == {"keep": 1}              # finished work untouched
    assert mgr.recover() == {"failed": 0, "requeued": 0}              # idempotent
    mgr.shutdown(True)


def test_finished_models_survive_restart_via_api(client, main, alice, alice_churn):
    """The registry on disk, not memory, is the source of truth: a brand-new Store sees the model and files."""
    fresh = Store.from_env(main.STORE.data_dir)  # same wiring as production: SQLite or Postgres+S3 per env
    m = fresh.get_model("alice", alice_churn["model"])
    assert m["active_version_id"] == alice_churn["version"]
    vdir = fresh.version_dir("alice", alice_churn["model"], alice_churn["version"])
    assert all((vdir / f).exists() for f in ("pipeline.joblib", "metadata.json", "drift_baselines.json", "cleaned.csv"))
    # a cold cache (like a restarted server) serves predictions from disk
    main.MODEL_CACHE.evict_model([alice_churn["version"]])
    r = client.post("/predict", headers=alice, params={"model_id": alice_churn["model"]},
                    json={"data": [{"x1": 0.1, "x2": 0.2, "city": "south"}]})
    assert r.status_code == 200
    fresh.close()
    if main.STORE._mirror is not None:  # a second Store in one process takes over the backup hook; give it back
        from src.monitoring import _io
        _io.set_write_hook(main.STORE._mirror.mark)
