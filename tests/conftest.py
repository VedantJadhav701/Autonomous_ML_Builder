import os
import socket
import time
import uuid
from pathlib import Path

import jwt
import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parent.parent
SECRET = "integration-test-secret-at-least-32-bytes!!"

# Keep CPU use modest on laptops: training uses n_jobs=-1 which honours this cap.
os.environ.setdefault("LOKY_MAX_CPU_COUNT", "2")
os.environ.setdefault("OMP_NUM_THREADS", "2")


def make_token(sub: str, exp_in: int = 3600) -> str:
    return jwt.encode({"sub": sub, "aud": "authenticated", "exp": int(time.time()) + exp_in}, SECRET, algorithm="HS256")


@pytest.fixture(scope="session")
def workdir(tmp_path_factory, request):
    """Run the app from a temp dir so training never touches the repo.
    `TEST_BACKEND=durable` runs the whole API suite on PostgreSQL + S3 instead of SQLite + local disk."""
    d = tmp_path_factory.mktemp("engine")
    old = os.getcwd()
    os.chdir(d)
    mp = pytest.MonkeyPatch()
    if os.getenv("TEST_BACKEND") == "durable":
        mp.setenv("DATABASE_URL", request.getfixturevalue("pg_url"))
        mp.setenv("S3_ENDPOINT_URL", request.getfixturevalue("s3_endpoint"))
        mp.setenv("S3_BUCKET", "autostack-test")
        mp.setenv("S3_PREFIX", f"api-{uuid.uuid4().hex[:8]}")
        mp.setenv("S3_ACCESS_KEY_ID", "test")
        mp.setenv("S3_SECRET_ACCESS_KEY", "test")
    else:
        mp.delenv("DATABASE_URL", raising=False)
        mp.delenv("S3_BUCKET", raising=False)
    mp.setenv("DATA_DIR", str(d / "data"))
    mp.setenv("SUPABASE_JWT_SECRET", SECRET)
    mp.delenv("AUTH_MODE", raising=False)
    mp.delenv("SUPABASE_URL", raising=False)
    yield d
    mp.undo()
    os.chdir(old)


@pytest.fixture(scope="session")
def main(workdir):
    import app.main as m  # imported after env + chdir so it uses the temp data dir
    return m


@pytest.fixture(scope="session")
def client(main):
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:  # runs the lifespan (job recovery) like production
        yield c


@pytest.fixture(scope="session")
def alice():
    return {"Authorization": f"Bearer {make_token('alice')}"}


@pytest.fixture(scope="session")
def bob():
    return {"Authorization": f"Bearer {make_token('bob')}"}


@pytest.fixture(scope="session")
def datasets(workdir):
    rng = np.random.default_rng(7)
    n = 400
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    city = rng.choice(["north", "south", "east"], size=n)
    y_str = np.where(x1 + 0.5 * x2 + rng.normal(0, 0.7, n) > 0.3, "yes", "no")
    pd.DataFrame({"x1": x1, "x2": x2, "city": city, "churn": y_str}).to_csv(workdir / "binary_str.csv", index=False)
    y_multi = np.select([x1 < -0.4, x1 > 0.4], ["low", "high"], default="mid")
    pd.DataFrame({"x1": x1, "x2": x2, "city": city, "tier": y_multi}).to_csv(workdir / "multi.csv", index=False)
    return {
        "credit": (REPO / "sample_data" / "credit_default_classification.csv", "default"),
        "house": (REPO / "sample_data" / "house_price_regression.csv", "price"),
        "binary_str": (workdir / "binary_str.csv", "churn"),
        "multi": (workdir / "multi.csv", "tier"),
    }


@pytest.fixture(scope="session")
def train(client):
    def _train(path: Path, target: str, headers: dict, expect: str = "done", **form) -> str:
        with open(path, "rb") as f:
            r = client.post("/train", files={"file": (Path(path).name, f, "text/csv")},
                            data={"target_column": target, **form}, headers=headers)
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        for _ in range(900):
            s = client.get(f"/status/{job_id}", headers=headers).json()
            if s["status"] in ("done", "failed"):
                break
            time.sleep(0.5)
        assert s["status"] == expect, s
        return job_id
    return _train


# Shared, trained-once fixtures (each real training takes several seconds)

@pytest.fixture(scope="session")
def alice_credit(client, train, datasets, alice):
    path, target = datasets["credit"]
    job = train(path, target, alice, name="Credit risk")
    res = client.get(f"/results/{job}", headers=alice).json()
    return {"job": job, "model": res["model_id"], "version": res["version_id"], "result": res}


@pytest.fixture(scope="session")
def alice_churn(client, train, datasets, alice):
    path, target = datasets["binary_str"]
    job = train(path, target, alice, name="Churn")
    res = client.get(f"/results/{job}", headers=alice).json()
    return {"job": job, "model": res["model_id"], "version": res["version_id"], "result": res}


@pytest.fixture(scope="session")
def bob_churn(client, train, datasets, bob):
    path, target = datasets["binary_str"]
    job = train(path, target, bob, name="Bob churn")
    res = client.get(f"/results/{job}", headers=bob).json()
    return {"job": job, "model": res["model_id"], "version": res["version_id"], "result": res}


# ── durable backends (real PostgreSQL + an S3-compatible server), used to prove persistence ──────────

@pytest.fixture(scope="session")
def pg_url(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="needs `pip install pgserver` for the PostgreSQL tests")
    srv = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    yield srv.get_uri()
    srv.cleanup()


@pytest.fixture(scope="session")
def s3_endpoint():
    server_mod = pytest.importorskip("moto.server", reason="needs `pip install 'moto[server]'`")
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    srv = server_mod.ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)
    srv.start()
    import boto3
    boto3.client("s3", endpoint_url=f"http://127.0.0.1:{port}", aws_access_key_id="test",
                 aws_secret_access_key="test", region_name="us-east-1").create_bucket(Bucket="autostack-test")
    yield f"http://127.0.0.1:{port}"
    srv.stop()


@pytest.fixture()
def blobs(s3_endpoint):
    """A BlobStore in its own key-space, so tests never see each other's objects."""
    from src.blobstore import BlobStore
    return BlobStore("autostack-test", prefix=f"t-{uuid.uuid4().hex[:8]}", endpoint_url=s3_endpoint,
                     access_key_id="test", secret_access_key="test", region="us-east-1")


@pytest.fixture()
def durable_parts(pg_url, blobs):
    """(database_url, blobs) with the registry tables emptied."""
    import psycopg
    name = f"t_{uuid.uuid4().hex[:12]}"  # own database per test: never touches the API session's tables
    with psycopg.connect(pg_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    return pg_url.rsplit("/", 1)[0] + "/" + name, blobs


def wipe_registry(store) -> None:
    with store._conn() as c:
        c.execute("TRUNCATE api_keys, versions, jobs, models CASCADE")


@pytest.fixture(params=["sqlite", "durable"])
def store(request, tmp_path):
    """The same store tests run on SQLite and on PostgreSQL + object storage."""
    from src.store import Store
    if request.param == "sqlite":
        s = Store(tmp_path / "data")
    else:
        url, bl = request.getfixturevalue("durable_parts")
        s = Store(tmp_path / "data", database_url=url, blobs=bl)
    yield s
    s.close()
