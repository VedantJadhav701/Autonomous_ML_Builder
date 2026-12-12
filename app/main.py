"""
AutoStack engine API.

Every model, version, job and API key belongs to an owner (the signed-in user). Handlers always look
resources up through the owner, so another customer's ids simply look like they do not exist (404).
"""

import hashlib
import io
from starlette.concurrency import run_in_threadpool
import json as json_lib
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from app.schemas import (ActivateRequest, ApplyPolicyRequest, CreateKeyRequest, DecideResponse, DecisionItem,
                         DecisionParams, ExplainResponse, FeedbackRequest, PgConnectionModel, PgImportRequest,
                         PredictionRequest, PredictionResponse)
from src import cleaning, documents, ingest
from src.auth import Principal, auth_mode, config_problems, require_principal, require_user
from src.connectors.postgres import ConnectorError, PgConnection, import_table, list_tables
from src.jobs import JobManager
from src.monitoring.alerting import AlertManager
from src.monitoring.drift_detector import DriftDetector
from src.monitoring.logger import get_logger
from src.monitoring.performance import PerformanceTracker
from src.serving import LoadedModel, ModelCache, load_holdout
from src.store import Store
from src.training import MAX_ROWS, TOTAL_STEPS, run_training

logger = get_logger(__name__)


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, default)))
    except ValueError:
        return default


MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024  # scans are larger than the tables they contain
MAX_ROWS_PER_REQUEST = 1000
MAX_ACTIVE_JOBS_PER_OWNER = _int_env("MAX_ACTIVE_JOBS_PER_OWNER", 2)
MAX_MODELS_PER_OWNER = _int_env("MAX_MODELS_PER_OWNER", 50)
EXPLAIN_CACHE_SIZE = 100

STORE = Store.from_env(os.getenv("DATA_DIR", "data"))
MODEL_CACHE = ModelCache(STORE)
JOB_MANAGER = JobManager(STORE, run_training, max_workers=_int_env("MAX_CONCURRENT_JOBS", 1))
EXPLAIN_CACHE: Dict[Tuple[str, str], Any] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    for problem in config_problems():
        logger.warning(problem)
    logger.info(f"Storage: registry={STORE.db.dialect}, artifacts={'object storage + local cache' if STORE.blobs else 'local disk only'}")
    if not STORE.durable:
        logger.warning("Storage is not durable (needs DATABASE_URL and S3_BUCKET): data is lost if this server's disk is wiped.")
    JOB_MANAGER.recover()
    yield
    JOB_MANAGER.shutdown()
    STORE.flush()


app = FastAPI(title="AutoStack - Autonomous ML Builder", version="3.0.0", lifespan=lifespan)
app.state.store = STORE

_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=False,  # auth uses the Authorization header, never cookies
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)


# ── errors ───────────────────────────────────────────────────────────────────

def _json_safe(obj):
    """Replaces non-finite floats (inf/nan) so error payloads can always be serialised."""
    if isinstance(obj, float) and not np.isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc: RequestValidationError):
    # FastAPI's default handler echoes the bad input back; an inf/nan input would make it crash with a 500.
    errors = exc.errors()
    if request.url.path.startswith("/connectors/"):  # never echo anything that may contain a database password
        errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in errors]
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(errors))})


def _not_found(what: str = "Not found.") -> HTTPException:
    return HTTPException(status_code=404, detail=what)


# ── helpers ──────────────────────────────────────────────────────────────────

def _owned_job(user: Principal, job_id: str) -> Dict[str, Any]:
    job = STORE.get_job(user.owner_id, job_id)
    if job is None:
        raise _not_found("Job not found.")
    return job


def _owned_model(user: Principal, model_id: str) -> Dict[str, Any]:
    model = STORE.get_model(user.owner_id, model_id)
    if model is None:
        raise _not_found("Model not found.")
    return model


def _resolve_live(principal: Principal, model_id: Optional[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Finds the (model, active version) a caller means. API keys are pinned to their own model."""
    if principal.kind == "api_key":
        if model_id and model_id != principal.model_id:
            raise _not_found("Model not found.")
        model_id = principal.model_id
    if model_id:
        model = STORE.get_model(principal.owner_id, model_id)
    else:
        model = STORE.latest_servable_model(principal.owner_id)
        if model is None:
            raise HTTPException(status_code=503, detail="No model loaded. Train a model first.")
    if model is None:
        raise _not_found("Model not found.")
    version = STORE.active_version(principal.owner_id, model["id"])
    if version is None:
        raise HTTPException(status_code=503, detail="This model has no live version yet.")
    return model, version


def _load(principal: Principal, version: Dict[str, Any]) -> LoadedModel:
    try:
        return MODEL_CACHE.get(principal.owner_id, version)
    except FileNotFoundError:
        logger.error(f"Artifacts missing for version {version['id']}")
        raise HTTPException(status_code=500, detail="Model files are missing on the server. Please retrain.")


def _monitors(loaded: LoadedModel, task_type: str) -> Tuple[AlertManager, DriftDetector, PerformanceTracker]:
    alerts = AlertManager(loaded.vdir, label=loaded.model_id)
    drift = DriftDetector(loaded.vdir, alerts)
    return alerts, drift, PerformanceTracker(loaded.vdir, task_type, alerts, drift)


def _check_rows(request: PredictionRequest) -> pd.DataFrame:
    if not request.data:
        raise HTTPException(status_code=400, detail="data must contain at least one case.")
    if len(request.data) > MAX_ROWS_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"At most {MAX_ROWS_PER_REQUEST} cases per request.")
    return pd.DataFrame([item.model_dump() for item in request.data])


def _model_input(loaded: LoadedModel, request: PredictionRequest) -> pd.DataFrame:
    """Cleans prediction input exactly as the training data was cleaned. A value it cannot read is an error:
    quietly treating it as missing would score the case on made-up information."""
    try:
        return cleaning.prepare(_check_rows(request), loaded.metadata.get("cleaning"), strict=True)
    except cleaning.CleaningError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _model_summary(model: Dict[str, Any]) -> Dict[str, Any]:
    active = STORE.get_version(model["owner_id"], model["active_version_id"]) if model["active_version_id"] else None
    return {
        "id": model["id"], "name": model["name"], "task_type": model["task_type"], "target_col": model["target_col"],
        "created_at": model["created_at"], "updated_at": model["updated_at"],
        "active_version_id": model["active_version_id"],
        "active_version_no": active["version_no"] if active else None,
        "metrics": active["metrics"] if active else None,
    }


def _version_summary(version: Dict[str, Any], active_id: Optional[str]) -> Dict[str, Any]:
    return {
        "id": version["id"], "version_no": version["version_no"], "job_id": version["job_id"],
        "model_name": version["model_name"], "metrics": version["metrics"], "summary": version["summary"],
        "created_at": version["created_at"], "is_active": version["id"] == active_id,
        "has_policy": version["policy"] is not None,
    }


# ── public ───────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {"status": "online", "service": "AutoStack Engine", "version": app.version,
            "message": "Autonomous ML Builder backend is running. Use /docs for API documentation."}


@app.get("/health")
def health_check(request: Request):
    """Liveness for everyone; model details only for a caller who is signed in."""
    info: Dict[str, Any] = {"status": "ok", "auth_mode": auth_mode(), "pipeline_loaded": False,
                            "explainer_loaded": False, "model_name": None, "task_type": None,
                            "storage": {"registry": STORE.db.dialect, "artifacts": "object-storage" if STORE.blobs else "local",
                                        "durable": STORE.durable}}
    try:
        principal = require_principal(request)
        model, version = _resolve_live(principal, None)
        vdir = STORE.version_dir(principal.owner_id, model["id"], version["id"])
        info.update(pipeline_loaded=(vdir / "pipeline.joblib").exists(),
                    explainer_loaded=(vdir / "explainer.joblib").exists(),
                    model_name=version["model_name"], task_type=model["task_type"], model_id=model["id"])
    except HTTPException:
        pass
    return info


@app.get("/public/report/{token}")
def public_report(token: str):
    """A finished training report shared by its owner through an unguessable link."""
    job = STORE.get_shared_result(token)
    if job is None or job["result"] is None:
        raise _not_found("This report link is invalid or was revoked.")
    # The cleaning report quotes values from the uploaded file, so it stays private.
    return {k: v for k, v in job["result"].items() if k not in ("cleaning", "file_notes")}


# ── training ─────────────────────────────────────────────────────────────────

async def _read_upload(file: UploadFile) -> Tuple[pd.DataFrame, list]:
    """Any accepted file type -> (table of text cells, notes about how it was read)."""
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 5 MB limit.")
    try:
        return await run_in_threadpool(ingest.read_table, raw, file.filename or "")
    except ingest.IngestError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _as_csv(df: pd.DataFrame) -> bytes:
    data = ingest.to_csv_bytes(df)
    if len(data) > MAX_UPLOAD_BYTES:  # compressed formats can grow when unpacked
        raise HTTPException(status_code=413, detail="As a table this file exceeds 5 MB. Upload fewer rows.")
    return data


@app.post("/ingest")
async def ingest_file(file: UploadFile = File(...), password: Optional[str] = Form(None, max_length=200),
                      user: Principal = Depends(require_user)):
    """Converts CSV, Excel, JSON, PDF or a photo into the CSV the rest of the studio works with.

    Tables read from a PDF or image come back with needs_review=true and the doubtful cells listed: they are not
    meant to be used until a person has looked at them. Training endpoints do not accept documents directly.
    """
    name = (file.filename or "").lower()
    if not name.endswith(documents.DOCUMENT_TYPES):
        df, notes = await _read_upload(file)
        return {"csv": _as_csv(df).decode("utf-8"), "rows": len(df), "columns": [str(c) for c in df.columns],
                "notes": notes, "needs_review": False, "flags": []}

    raw = await file.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 10 MB limit.")
    with _connector_slot(user.owner_id):  # reading a scan takes a while; one customer must not hog the server
        try:
            doc = await run_in_threadpool(documents.read_document, raw, name, password)
        except documents.PasswordRequired as e:
            raise HTTPException(status_code=422, detail=str(e))
        except ingest.IngestError as e:
            raise HTTPException(status_code=400, detail=str(e))
    df = doc.table
    return {"csv": _as_csv(df).decode("utf-8"), "rows": len(df), "columns": [str(c) for c in df.columns],
            "notes": doc.notes, "needs_review": True, "flags": doc.flags}


@app.post("/analyze-csv")
async def analyze_csv(file: UploadFile = File(...), user: Principal = Depends(require_user)):
    """Quickly scans an upload to suggest the target column."""
    df, _ = await _read_upload(file)
    from src.data_profiler import DataProfiler
    return {"suggested_target": DataProfiler.suggest_target_column(df), "columns": [str(c) for c in df.columns]}


def _parse_columns(raw: str) -> list:
    try:
        v = json_lib.loads(raw or "[]")
    except json_lib.JSONDecodeError:
        raise HTTPException(status_code=400, detail="exclude_columns must be a JSON list of column names.")
    if not isinstance(v, list) or len(v) > 1000 or not all(isinstance(c, str) and len(c) <= 256 for c in v):
        raise HTTPException(status_code=400, detail="exclude_columns must be a JSON list of column names.")
    return v


@app.post("/data-health")
async def data_health(
    file: UploadFile = File(...),
    target_column: str = Form(..., min_length=1, max_length=256),
    exclude_columns: str = Form("[]", max_length=20000),
    user: Principal = Depends(require_user),
):
    """Checks an upload for leakage and data-quality problems before any training happens."""
    excluded = _parse_columns(exclude_columns)
    df, notes = await _read_upload(file)
    from src.data_health import assess

    def check():
        cleaned, _, changes = cleaning.fit(df)
        return {**assess(cleaned, target_column, excluded), "cleaning": changes, "file_notes": notes}

    return await run_in_threadpool(check)


# ── database connectors ──────────────────────────────────────────────────────
MAX_CONNECTOR_REQUESTS_PER_OWNER = 2
_connector_slots: Dict[str, int] = {}
_connector_lock = threading.Lock()


@contextmanager
def _connector_slot(owner_id: str):
    """An import can take a minute; stop one customer from tying up every worker."""
    with _connector_lock:
        if _connector_slots.get(owner_id, 0) >= MAX_CONNECTOR_REQUESTS_PER_OWNER:
            raise HTTPException(status_code=429, detail="Requests are already running. Wait for one to finish.")
        _connector_slots[owner_id] = _connector_slots.get(owner_id, 0) + 1
    try:
        yield
    finally:
        with _connector_lock:
            _connector_slots[owner_id] -= 1


def _pg_connection(m: PgConnectionModel) -> PgConnection:
    return PgConnection(host=m.host, port=m.port, database=m.database, user=m.user,
                        password=m.password.get_secret_value(), sslmode=m.sslmode)


@app.post("/connectors/postgres/tables")
def pg_tables(body: PgConnectionModel, user: Principal = Depends(require_user)):
    """Lists the tables and columns the given database user can read."""
    with _connector_slot(user.owner_id):
        try:
            return {"tables": list_tables(_pg_connection(body))}
        except ConnectorError as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.post("/connectors/postgres/import")
def pg_import(body: PgImportRequest, user: Principal = Depends(require_user)):
    """Returns a table (or a random sample of it) as CSV, ready for data health and training."""
    with _connector_slot(user.owner_id):
        try:
            r = import_table(_pg_connection(body.connection), body.table_schema, body.table, body.columns,
                             max_rows=MAX_ROWS, max_bytes=MAX_UPLOAD_BYTES)
        except ConnectorError as e:
            raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"Imported {r['rows']} of {r['total_rows']} rows from a database for one user")
    return r


@app.post("/train")
async def start_training(
    file: UploadFile = File(...),
    target_column: str = Form(..., min_length=1, max_length=256),
    task_type: str = Form("auto"),
    aggressive: str = Form("false"),
    model_id: Optional[str] = Form(None),
    name: Optional[str] = Form(None, max_length=120),
    activate: str = Form("true"),
    exclude_columns: str = Form("[]", max_length=20000),
    user: Principal = Depends(require_user),
):
    """Queues a training run. With model_id it adds a new version to that model; otherwise it creates a model."""
    if task_type not in ("auto", "classification", "regression"):
        raise HTTPException(status_code=400, detail="task_type must be auto, classification or regression.")
    df, notes = await _read_upload(file)
    raw = _as_csv(df)

    if model_id:
        _owned_model(user, model_id)
    elif STORE.count_models(user.owner_id) >= MAX_MODELS_PER_OWNER:
        raise HTTPException(status_code=409, detail=f"Model limit reached ({MAX_MODELS_PER_OWNER}). Delete one first.")
    if STORE.count_active_jobs(user.owner_id) >= MAX_ACTIVE_JOBS_PER_OWNER:
        raise HTTPException(status_code=429, detail="You already have training jobs in progress. Wait for one to finish.")

    excluded = _parse_columns(exclude_columns)
    params = {"exclude_columns": excluded, "target_column": target_column, "task_type": task_type, "aggressive": aggressive.lower() == "true",
              "model_id": model_id, "name": name, "activate": activate.lower() != "false", "filename": file.filename,
              "file_notes": notes}
    job_id = STORE.create_job(user.owner_id, params, model_id=model_id)
    try:
        STORE.save_upload(job_id, raw)
    except Exception as e:  # disk full, or object storage unreachable
        STORE.update_job(job_id, status="failed", error="Could not store the upload.", progress=-1)
        logger.error(f"Upload write failed: {e}")
        raise HTTPException(status_code=500, detail="Could not store the upload.")
    JOB_MANAGER.submit(job_id)
    return {"job_id": job_id}


@app.get("/status/{job_id}")
def job_status(job_id: str, user: Principal = Depends(require_user)):
    job = _owned_job(user, job_id)
    eta = None
    if job["status"] == "running" and job["progress"] > 5 and job["started_at"]:
        elapsed = time.time() - job["started_at"]
        eta = max(0, int((elapsed / job["progress"]) * 100 - elapsed))
    return {"job_id": job_id, "stage": job["stage"], "step": job["step"], "total_steps": TOTAL_STEPS,
            "progress": job["progress"], "status": job["status"], "error": job["error"], "eta_seconds": eta,
            "model_id": job["model_id"], "version_id": job["version_id"]}


@app.get("/results/{job_id}")
def job_results(job_id: str, user: Principal = Depends(require_user)):
    job = _owned_job(user, job_id)
    if job["status"] != "done":
        raise HTTPException(status_code=400, detail=f"Job not complete (status: {job['status']}).")
    return job["result"]


@app.post("/jobs/{job_id}/share")
def share_job(job_id: str, user: Principal = Depends(require_user)):
    """Creates (or returns) an unguessable public link token for a finished report."""
    _owned_job(user, job_id)
    token = STORE.create_share_token(user.owner_id, job_id)
    if token is None:
        raise HTTPException(status_code=400, detail="Only finished jobs can be shared.")
    return {"token": token}


@app.delete("/jobs/{job_id}/share")
def unshare_job(job_id: str, user: Principal = Depends(require_user)):
    _owned_job(user, job_id)
    STORE.revoke_share_token(user.owner_id, job_id)
    return {"revoked": True}


@app.get("/download-model/{job_id}")
def download_model(job_id: str, format: str = "joblib", user: Principal = Depends(require_user)):
    if format not in ("joblib", "pkl"):
        raise HTTPException(status_code=400, detail="Format must be one of: joblib, pkl")
    _owned_job(user, job_id)
    version = STORE.get_version_by_job(user.owner_id, job_id)
    if version is None:
        raise _not_found("Model artifact not found for this job.")
    path = STORE.version_dir(user.owner_id, version["model_id"], version["id"]) / "pipeline.joblib"
    if not path.exists():
        raise _not_found("Model artifact not found for this job.")
    return FileResponse(path=path, filename=f"autostack_{version['model_name']}_{job_id[:8]}.{format}")


@app.get("/download-clean-data/{job_id}")
def download_clean_data(job_id: str, user: Principal = Depends(require_user)):
    _owned_job(user, job_id)
    version = STORE.get_version_by_job(user.owner_id, job_id)
    path = (STORE.version_dir(user.owner_id, version["model_id"], version["id"]) / "cleaned.csv") if version else None
    if path is None or not path.exists():
        raise _not_found("Cleaned data not available.")
    return Response(content=path.read_bytes(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="autostack_cleaned_data_{job_id[:8]}.csv"'})


# ── models, versions, keys ───────────────────────────────────────────────────

@app.get("/models")
def list_models(user: Principal = Depends(require_user)):
    return {"models": [_model_summary(m) for m in STORE.list_models(user.owner_id)]}


@app.get("/models/{model_id}")
def get_model(model_id: str, user: Principal = Depends(require_user)):
    model = _owned_model(user, model_id)
    versions = STORE.list_versions(user.owner_id, model_id)
    return {**_model_summary(model),
            "versions": [_version_summary(v, model["active_version_id"]) for v in versions]}


@app.post("/models/{model_id}/activate")
def activate_version(model_id: str, req: ActivateRequest, user: Principal = Depends(require_user)):
    """Makes a version the live one. Also how you roll back."""
    _owned_model(user, model_id)
    if not STORE.activate_version(user.owner_id, model_id, req.version_id):
        raise _not_found("Version not found for this model.")
    return {"model_id": model_id, "active_version_id": req.version_id}


@app.delete("/models/{model_id}")
def delete_model(model_id: str, user: Principal = Depends(require_user)):
    _owned_model(user, model_id)
    version_ids = [v["id"] for v in STORE.list_versions(user.owner_id, model_id)]
    STORE.delete_model(user.owner_id, model_id)
    MODEL_CACHE.evict_model(version_ids)
    for key in [k for k in EXPLAIN_CACHE if k[0] in version_ids]:
        EXPLAIN_CACHE.pop(key, None)
    return {"deleted": True}


@app.post("/models/{model_id}/keys")
def create_key(model_id: str, req: CreateKeyRequest, user: Principal = Depends(require_user)):
    """Creates an API key that can only call prediction endpoints for this model. The key is shown once."""
    created = STORE.create_api_key(user.owner_id, model_id, req.name.strip() or "API key")
    if created is None:
        raise _not_found("Model not found.")
    record, plaintext = created
    return {**record, "key": plaintext}


@app.get("/models/{model_id}/keys")
def list_keys(model_id: str, user: Principal = Depends(require_user)):
    _owned_model(user, model_id)
    return {"keys": STORE.list_api_keys(user.owner_id, model_id)}


@app.delete("/keys/{key_id}")
def revoke_key(key_id: str, user: Principal = Depends(require_user)):
    if not STORE.revoke_api_key(user.owner_id, key_id):
        raise _not_found("Key not found.")
    return {"revoked": True}


# ── inference ────────────────────────────────────────────────────────────────

@app.get("/metadata")
def get_metadata(model_id: Optional[str] = None, principal: Principal = Depends(require_principal)):
    """Feature schema of the live version, so the UI can build an input form."""
    try:
        model, version = _resolve_live(principal, model_id)
    except HTTPException as e:
        if e.status_code == 503:
            return {"available": False}
        raise
    loaded = _load(principal, version)
    return {"available": True, **loaded.metadata, "model_id": model["id"], "version_id": version["id"],
            "version_no": version["version_no"]}


@app.post("/predict", response_model=PredictionResponse)
def predict(request: PredictionRequest, model_id: Optional[str] = None,
            principal: Principal = Depends(require_principal)):
    model, version = _resolve_live(principal, model_id)
    loaded = _load(principal, version)
    df = _model_input(loaded, request)
    n = len(df)
    request_ids = (request.request_ids if request.request_ids and len(request.request_ids) == n
                   else [str(uuid.uuid4()) for _ in range(n)])
    try:
        preds = loaded.pipeline.predict(df)
    except Exception as e:
        logger.error(f"Inference error: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))
    preds_list = preds.tolist() if hasattr(preds, "tolist") else list(preds)
    mapping = loaded.metadata.get("target_mapping")
    if mapping:
        preds_list = [mapping.get(str(p), p) for p in preds_list]

    _, drift, perf = _monitors(loaded, model["task_type"])
    for step in (lambda: drift.observe(df), lambda: perf.stage_predictions(request_ids, preds_list)):
        try:
            step()
        except Exception as e:  # monitoring must never break a prediction
            logger.warning(f"Monitoring step failed (non-fatal): {e}")
    return PredictionResponse(predictions=preds_list, request_ids=request_ids,
                              model_id=model["id"], version_id=version["id"])


@app.post("/explain", response_model=ExplainResponse)
def explain(request: PredictionRequest, model_id: Optional[str] = None,
            principal: Principal = Depends(require_principal)):
    model, version = _resolve_live(principal, model_id)
    loaded = _load(principal, version)
    if loaded.explainer is None:
        raise HTTPException(status_code=503, detail="This model has no explainer.")
    df = _model_input(loaded, request)
    input_data = [item.model_dump() for item in request.data]
    cache_key = (version["id"], hashlib.md5(json_lib.dumps(input_data, sort_keys=True, default=str).encode()).hexdigest())
    if cache_key in EXPLAIN_CACHE:
        return ExplainResponse(explainability=EXPLAIN_CACHE[cache_key])
    try:
        df = df.head(50)
        preprocessor = loaded.pipeline.named_steps.get("preprocessor")
        X = preprocessor.transform(df)
        if hasattr(X, "toarray"):
            X = X.toarray()
        explainer = loaded.explainer
        raw = explainer(X).values if callable(explainer) else explainer.shap_values(X)
        names = list(preprocessor.get_feature_names_out())
        if isinstance(raw, list):
            arr = raw[-1]
        elif isinstance(raw, np.ndarray) and raw.ndim == 3:
            arr = raw[:, :, -1]
        else:
            arr = raw
        explanations = []
        for i in range(len(arr)):
            row, contribs = arr[i], {}
            for j in range(min(len(names), len(row))):
                v = row[j]
                contribs[names[j]] = float(v) if np.isscalar(v) else float(v[-1])
            explanations.append(contribs)
    except Exception as e:
        logger.error(f"Explain error: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))
    if len(EXPLAIN_CACHE) >= EXPLAIN_CACHE_SIZE:
        EXPLAIN_CACHE.pop(next(iter(EXPLAIN_CACHE)))
    EXPLAIN_CACHE[cache_key] = explanations
    return ExplainResponse(explainability=explanations)


@app.post("/feedback")
def feedback(request: FeedbackRequest, model_id: Optional[str] = None,
             principal: Principal = Depends(require_principal)):
    """Reports real outcomes for earlier predictions so live performance can be measured."""
    if len(request.request_ids) != len(request.truths):
        raise HTTPException(status_code=400, detail="request_ids and truths must have the same length.")
    if len(request.request_ids) > 10_000:
        raise HTTPException(status_code=400, detail="At most 10000 outcomes per request.")
    model, version = _resolve_live(principal, model_id)
    loaded = _load(principal, version)
    _, _, perf = _monitors(loaded, model["task_type"])
    truths = request.truths
    spec = ((loaded.metadata.get("cleaning") or {}).get("columns") or {}).get(model["target_col"])
    if spec:  # "yes " must count as "Yes", and "Rs. 5,000" as 5000
        column = cleaning.apply(pd.DataFrame({model["target_col"]: truths}, dtype=object),
                                {"columns": {model["target_col"]: spec}})[model["target_col"]]
        truths = [raw if pd.isna(v) else (v.item() if hasattr(v, "item") else v) for raw, v in zip(truths, column)]
    out = perf.log_feedback(request.request_ids, truths)
    return {"status": "Feedback logged.", **out}


@app.get("/alerts")
def get_alerts(model_id: Optional[str] = None, principal: Principal = Depends(require_principal)):
    try:
        model, version = _resolve_live(principal, model_id)
    except HTTPException as e:
        if e.status_code == 503:
            return {"alerts": []}
        raise
    loaded = _load(principal, version)
    return {"alerts": AlertManager(loaded.vdir).get_history()}


@app.get("/monitoring")
def monitoring(model_id: Optional[str] = None, principal: Principal = Depends(require_principal)):
    model, version = _resolve_live(principal, model_id)
    loaded = _load(principal, version)
    alerts, drift, perf = _monitors(loaded, model["task_type"])
    return {"model_id": model["id"], "version_id": version["id"], "alerts": alerts.get_history(),
            "drift": drift.latest_state(), "live_performance": perf.metrics(),
            "training_metrics": version["metrics"]}


# ── decision engine ──────────────────────────────────────────────────────────

def _decision_inputs(user: Principal, job_id: str, event_class: str):
    """Resolves a finished job's holdout data for the chosen event class."""
    job = _owned_job(user, job_id)
    if job["status"] != "done":
        raise HTTPException(status_code=400, detail=f"Job not complete (status: {job['status']}).")
    version = STORE.get_version_by_job(user.owner_id, job_id)
    result = job["result"] or {}
    if version is None or not result.get("decision_supported"):
        raise HTTPException(status_code=400,
                            detail=result.get("decision_reason") or "Decision simulator is not available for this model.")
    labels = result.get("class_labels") or []
    holdout = load_holdout(STORE.version_dir(user.owner_id, version["model_id"], version["id"]))
    if holdout is None:
        raise HTTPException(status_code=400, detail="Holdout data for this model is no longer available.")
    if event_class not in labels:
        raise HTTPException(status_code=400, detail=f"event_class must be one of {labels}.")
    idx = labels.index(event_class)
    return version, holdout["y_idx"] == idx, holdout["proba"][:, idx], idx


def _cost_model(req: DecisionParams):
    from src.decision_engine import CostModel
    return CostModel(value_tp=req.value_tp, value_tn=req.value_tn, cost_fp=req.cost_fp,
                     cost_fn=req.cost_fn, volume=req.volume)


@app.post("/decision/simulate")
def decision_simulate(req: DecisionParams, user: Principal = Depends(require_user)):
    """Prices every decision threshold in money terms on the held-out set."""
    from src.decision_engine import DecisionInputError, simulate
    _, y_event, p_event, _ = _decision_inputs(user, req.job_id, req.event_class)
    try:
        result = simulate(y_event, p_event, _cost_model(req))
    except DecisionInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"job_id": req.job_id, "event_class": req.event_class, **result}


@app.post("/decision/policy")
def decision_apply_policy(req: ApplyPolicyRequest, user: Principal = Depends(require_user)):
    """Saves a threshold as the decision policy of this model version (live when that version is active)."""
    from src.decision_engine import DecisionInputError
    version, _, _, idx = _decision_inputs(user, req.job_id, req.event_class)
    try:
        _cost_model(req).validate()
    except DecisionInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    policy = {
        "job_id": req.job_id, "event_class": req.event_class, "event_index": idx,
        "threshold": float(req.threshold),
        "costs": {"value_tp": req.value_tp, "value_tn": req.value_tn, "cost_fp": req.cost_fp,
                  "cost_fn": req.cost_fn, "volume": req.volume},
        "applied_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if not STORE.set_policy(user.owner_id, version["id"], policy):
        raise HTTPException(status_code=500, detail="Could not save the decision policy.")
    model = STORE.get_model(user.owner_id, version["model_id"])
    live = bool(model and model["active_version_id"] == version["id"])
    logger.info(f"Decision policy saved: flag '{req.event_class}' when P >= {req.threshold:.2f} (live={live})")
    return {"active": True, "live": live, "model_id": version["model_id"], "version_id": version["id"], **policy}


@app.get("/decision/policy")
def decision_get_policy(model_id: Optional[str] = None, principal: Principal = Depends(require_principal)):
    try:
        _, version = _resolve_live(principal, model_id)
    except HTTPException as e:
        if e.status_code == 503:
            return {"active": False}
        raise
    if not version["policy"]:
        return {"active": False}
    return {"active": True, "live": True, "version_id": version["id"], **version["policy"]}


@app.post("/decide", response_model=DecideResponse)
def decide(request: PredictionRequest, model_id: Optional[str] = None,
           principal: Principal = Depends(require_principal)):
    """Scores cases and returns act/pass decisions using the live version's decision policy."""
    model, version = _resolve_live(principal, model_id)
    policy = version["policy"]
    if not policy:
        raise HTTPException(status_code=409, detail="No decision policy set. Apply one in the Decisions studio first.")
    loaded = _load(principal, version)
    df = _model_input(loaded, request)
    try:
        proba = np.asarray(loaded.pipeline.predict_proba(df), dtype=float)
    except Exception as e:
        logger.error(f"Decide error: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))
    idx = int(policy["event_index"])
    if proba.ndim != 2 or proba.shape[1] <= idx:
        raise HTTPException(status_code=500, detail="Live model does not match the decision policy.")
    n = len(df)
    ids = (request.request_ids if request.request_ids and len(request.request_ids) == n
           else [str(uuid.uuid4()) for _ in range(n)])
    t = float(policy["threshold"])
    decisions = [DecisionItem(request_id=rid, event_probability=float(p), decision="act" if p >= t else "pass")
                 for rid, p in zip(ids, proba[:, idx])]
    return DecideResponse(decisions=decisions, event_class=policy["event_class"], threshold=t)
