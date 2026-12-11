import os
import time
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
def workdir(tmp_path_factory):
    """Run the app from a temp dir so training never touches the repo."""
    d = tmp_path_factory.mktemp("engine")
    old = os.getcwd()
    os.chdir(d)
    mp = pytest.MonkeyPatch()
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
