"""The whole path on a realistically messy workbook: upload, train, predict with raw values, report outcomes."""
import io

import numpy as np
import pandas as pd

from tests.conftest import make_token


def _inr(v):
    s = str(int(v))
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return "Rs. " + ",".join(([head] if head else []) + parts + [tail])


def _workbook(n=600):
    r = np.random.default_rng(0)
    income = r.integers(100_000, 900_000, n)
    dates = pd.to_datetime("2024-01-01") + pd.to_timedelta(r.integers(0, 700, n), "D")
    good = income + r.normal(0, 100_000, n) > 450_000
    repaid = np.where(good, r.choice(["Yes", "yes", "Y"], n), r.choice(["No", "n"], n))
    repaid[r.choice(n, 60, replace=False)] = ""
    df = pd.DataFrame({"monthly_income": [_inr(v) for v in income], "loan_date": dates.strftime("%d/%m/%Y"),
                       "city": r.choice(["Pune", "pune ", "PUNE", "Mumbai"], n),
                       "age": r.choice(["25", "31", "44", "N/A", "-"], n), "repaid": repaid})
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    return buf.getvalue()


def test_messy_excel_from_upload_to_feedback(client):
    user = {"Authorization": f"Bearer {make_token('messy-user')}"}
    book = _workbook()
    files = {"file": ("loans.xlsx", book, "application/octet-stream")}

    ingested = client.post("/ingest", files=files, headers=user).json()
    assert ingested["rows"] == 600 and ingested["csv"].startswith("monthly_income,")
    assert client.post("/analyze-csv", files=files, headers=user).json()["columns"][0] == "monthly_income"
    health = client.post("/data-health", files=files, data={"target_column": "repaid"}, headers=user).json()
    assert any(e["column"] == "monthly_income" for e in health["cleaning"])
    assert not any("loan_date" in f.get("columns", []) for f in health["findings"])

    job = client.post("/train", files=files, data={"target_column": "repaid"}, headers=user).json()["job_id"]
    import time
    for _ in range(600):
        status = client.get(f"/status/{job}", headers=user).json()
        if status["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    assert status["status"] == "done", status
    res = client.get(f"/results/{job}", headers=user).json()
    assert res["class_labels"] == ["No", "Yes"] and res["decision_supported"]
    assert res["plots"]["labels"] == ["No", "Yes"]
    assert res["n_samples"] == 540  # the 60 loans with no result were left out, not filled in
    assert any("no result" in e["change"] and e["count"] == 60 for e in res["cleaning"])
    assert "monthly_income" in "".join(res["feature_importance"])

    clean = pd.read_csv(io.StringIO(client.get(f"/download-clean-data/{job}", headers=user).text))
    assert len(clean) == 600 and clean["repaid"].isna().sum() == 60
    assert clean["monthly_income"].dtype.kind == "i" and set(clean["city"]) <= {"Pune", "PUNE", "pune", "Mumbai"}
    assert clean["city"].nunique() == 2 and clean["loan_date"].str.fullmatch(r"\d{4}-\d{2}-\d{2}").all()

    meta = client.get("/metadata", headers=user, params={"model_id": res["model_id"]}).json()
    assert meta["features"]["monthly_income"]["type"] == "number" and meta["features"]["loan_date"]["values"] is None

    params = {"model_id": res["model_id"]}
    cases = [{"monthly_income": "Rs. 8,50,000", "loan_date": "05/03/2024", "city": "pune", "age": "31"},
             {"monthly_income": 120000, "loan_date": "2024-03-05", "city": "Mumbai", "age": ""}]
    r = client.post("/predict", headers=user, params=params, json={"data": cases})
    assert r.status_code == 200, r.text
    assert r.json()["predictions"] == ["Yes", "No"]
    assert client.post("/explain", headers=user, params=params, json={"data": cases}).status_code == 200
    bad = client.post("/predict", headers=user, params=params, json={"data": [{**cases[0], "monthly_income": "lots"}]})
    assert bad.status_code == 400 and "monthly_income" in bad.json()["detail"]
    fed = client.post("/feedback", headers=user, params=params,
                      json={"request_ids": r.json()["request_ids"], "truths": ["y", "no"]})
    assert fed.status_code == 200 and fed.json()["resolved"] == 2
    token = client.post(f"/jobs/{job}/share", headers=user).json()["token"]
    shared = client.get(f"/public/report/{token}").json()
    assert "cleaning" not in shared and "file_notes" not in shared and "Rs." not in str(shared)
