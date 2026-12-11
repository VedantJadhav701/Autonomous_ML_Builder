import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def workdir(tmp_path_factory):
    """Run the app from a temp dir so training never touches the repo's models/ or reports."""
    d = tmp_path_factory.mktemp("engine")
    (d / "models").mkdir()
    old = os.getcwd()
    os.chdir(d)
    yield d
    os.chdir(old)


@pytest.fixture(scope="session")
def main(workdir):
    import app.main as m  # imported after chdir: starts with no model loaded
    return m


@pytest.fixture(scope="session")
def client(main):
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture(scope="session")
def datasets(workdir):
    rng = np.random.default_rng(7)
    n = 400
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    city = rng.choice(["north", "south", "east"], size=n)

    # Binary target with string labels
    y_str = np.where(x1 + 0.5 * x2 + rng.normal(0, 0.7, n) > 0.3, "yes", "no")
    pd.DataFrame({"x1": x1, "x2": x2, "city": city, "churn": y_str}).to_csv(workdir / "binary_str.csv", index=False)

    # Three classes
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
    def _train(path: Path, target: str) -> str:
        with open(path, "rb") as f:
            r = client.post("/train", files={"file": (path.name, f, "text/csv")},
                            data={"target_column": target})
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        for _ in range(600):
            s = client.get(f"/status/{job_id}").json()
            if s["status"] in ("done", "failed"):
                break
            time.sleep(0.5)
        assert s["status"] == "done", s
        return job_id
    return _train
