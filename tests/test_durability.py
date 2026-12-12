"""
Persistence proofs on REAL PostgreSQL + an S3-compatible server.

The scenario that matters in production: the server is rebuilt (disk gone, fresh container) and
everything customers created must still be there and still serve predictions.
"""
import json
import uuid
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

from src.blobstore import BlobStore
from src.monitoring.drift_detector import DriftDetector
from src.serving import ModelCache
from src.store import COMPLETE_MARKER, Store
from src.training import TrainingError, run_training

OWNER = "durable-owner"


def _csv(n=300, seed=3) -> bytes:
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    y = np.where(x1 + 0.4 * x2 + rng.normal(0, 0.6, n) > 0.2, "yes", "no")
    return pd.DataFrame({"x1": x1, "x2": x2, "city": rng.choice(["a", "b", "c"], n), "churn": y}).to_csv(index=False).encode()


def _train(store, csv=None, target="churn", **extra):
    job_id = store.create_job(OWNER, {"target_column": target})
    return run_training(store, job_id, OWNER, csv or _csv(), {"target_column": target, "name": "Churn", **extra}, lambda i: None)


@pytest.fixture()
def server_a(tmp_path, durable_parts, monkeypatch):
    monkeypatch.chdir(tmp_path)  # training writes report files to the cwd; keep them out of the repo
    url, bl = durable_parts
    s = Store(tmp_path / "server_a", database_url=url, blobs=bl)
    yield s
    s.close()


def test_a_rebuilt_server_still_serves_everything(server_a, tmp_path, durable_parts):
    url, bl = durable_parts
    result = _train(server_a)
    vid, mid = result["version_id"], result["model_id"]

    # production traffic after training: a monitoring file changes AFTER the version was published
    DriftDetector(server_a.version_dir(OWNER, mid, vid)).observe(pd.DataFrame({"x1": [0.1] * 40, "x2": [0.2] * 40, "city": ["a"] * 40}))
    server_a.flush()
    key = f"artifacts/{server_a._owner_dir_name(OWNER)}/{mid}/{vid}"
    assert bl.exists(f"{key}/pipeline.joblib") and bl.exists(f"{key}/{COMPLETE_MARKER}")
    assert bl.exists(f"{key}/recent_inputs.json")

    # ── the old server is gone: brand-new empty disk, same database + bucket ──
    server_b = Store(tmp_path / "server_b_brand_new_disk", database_url=url, blobs=bl)
    try:
        assert not any((tmp_path / "server_b_brand_new_disk" / "artifacts").rglob("*.joblib"))
        model = server_b.get_model(OWNER, mid)
        version = server_b.get_version(OWNER, vid)
        assert model["active_version_id"] == vid and version["version_no"] == 1
        assert server_b.get_model("someone-else", mid) is None  # isolation survives too

        loaded = ModelCache(server_b).get(OWNER, version)  # downloads on first use
        row = pd.DataFrame({"x1": [1.5, -1.5], "x2": [0.0, 0.0], "city": ["a", "b"]})
        pred = loaded.pipeline.predict(row)
        assert len(pred) == 2
        window = json.loads((server_b.version_dir(OWNER, mid, vid) / "recent_inputs.json").read_text())
        assert len(window) == 40  # monitoring state came back too
        assert (server_b.version_dir(OWNER, mid, vid) / COMPLETE_MARKER).exists()
    finally:
        server_b.close()


def test_new_version_on_rebuilt_server_continues_numbering(server_a, tmp_path, durable_parts):
    url, bl = durable_parts
    first = _train(server_a)
    server_b = Store(tmp_path / "fresh", database_url=url, blobs=bl)
    try:
        second = _train(server_b, model_id=first["model_id"])
        assert second["version_no"] == 2 and second["model_id"] == first["model_id"]
        assert [v["version_no"] for v in server_b.list_versions(OWNER, first["model_id"])] == [2, 1]
    finally:
        server_b.close()


def test_failed_training_leaves_nothing_behind(server_a, durable_parts):
    _, bl = durable_parts
    with pytest.raises(TrainingError):
        _train(server_a, target="not_a_column")
    assert bl.list_keys("artifacts/") == []
    assert server_a.list_models(OWNER) == []


def test_storage_outage_while_publishing_fails_cleanly(server_a, durable_parts):
    _, bl = durable_parts

    class Down(BlobStore):
        def put_bytes(self, *a, **k):
            raise ConnectionError("object storage unreachable")

    server_a.blobs = Down(bl.bucket, prefix=bl.prefix, client=bl._s3)
    with pytest.raises(ConnectionError):
        _train(server_a)
    assert server_a.list_models(OWNER) == []                      # no registry row pointing at missing files
    assert bl.list_keys("artifacts/") == []                       # partial uploads cleaned
    assert not list(server_a.artifact_root.rglob("*.joblib"))     # and no local debris


def test_deleting_a_model_removes_its_stored_files(server_a, durable_parts):
    _, bl = durable_parts
    r = _train(server_a)
    assert bl.list_keys("artifacts/")
    assert server_a.delete_model(OWNER, r["model_id"]) is True
    assert bl.list_keys("artifacts/") == []


def test_incomplete_remote_version_is_never_served(server_a, tmp_path, durable_parts):
    """Files without the completion marker (an upload that died midway) must not be trusted."""
    url, bl = durable_parts
    mid, vid = str(uuid.uuid4()), str(uuid.uuid4())
    key = f"artifacts/{server_a._owner_dir_name(OWNER)}/{mid}/{vid}"
    bl.put_bytes(f"{key}/pipeline.joblib", b"garbage")
    fresh = Store(tmp_path / "x", database_url=url, blobs=bl)
    try:
        assert not (fresh.version_dir(OWNER, mid, vid) / "pipeline.joblib").exists()
    finally:
        fresh.close()


def test_stale_local_partial_dir_is_replaced_by_the_complete_remote_copy(server_a, tmp_path, durable_parts):
    url, bl = durable_parts
    r = _train(server_a)
    fresh = Store(tmp_path / "y", database_url=url, blobs=bl)
    try:
        junk = fresh.artifact_root / fresh._owner_dir_name(OWNER) / r["model_id"] / r["version_id"]
        junk.mkdir(parents=True)
        (junk / "pipeline.joblib").write_bytes(b"half written")
        vdir = fresh.version_dir(OWNER, r["model_id"], r["version_id"])
        assert (vdir / "pipeline.joblib").stat().st_size > 1000
    finally:
        fresh.close()


def test_queued_upload_survives_a_rebuilt_server(server_a, tmp_path, durable_parts):
    url, bl = durable_parts
    job = server_a.create_job(OWNER, {"target_column": "y"})
    server_a.save_upload(job, b"a,b\n1,2\n")
    fresh = Store(tmp_path / "z", database_url=url, blobs=bl)
    try:
        assert fresh.load_upload(job) == b"a,b\n1,2\n"
        fresh.drop_upload(job)
        assert fresh.load_upload(job) is None and not bl.exists(f"uploads/{job}.csv")
    finally:
        fresh.close()


def test_health_reports_storage_mode(server_a):
    assert server_a.durable is True
    assert Store(server_a.data_dir / "plain").durable is False


def test_model_files_are_stored_compressed(server_a, durable_parts):
    """Hosted buckets cap object size (50 MB on Supabase free), so artifacts must not be saved raw."""
    _train(server_a)
    stored = list(Path(server_a.data_dir).rglob("pipeline.joblib"))
    stored += list(Path(server_a.data_dir).rglob("explainer.joblib"))
    assert stored
    for f in stored:
        assert f.read_bytes()[:1] == b"\x78", f"{f.name} is not zlib-compressed"
        assert joblib.load(f) is not None
