"""
Persistent registry for customers' models, versions, jobs and API keys.

Metadata lives in one SQLite file (WAL mode, a fresh connection per operation so it is safe
across threads). Heavy artifacts (pipelines, explainers, holdout data) live in files under
`<data_dir>/artifacts/<owner_hash>/<model_id>/<version_id>/`.

Isolation rule: every public method that takes an `owner_id` filters on it, and returns None /
False for rows that belong to someone else, so callers can answer 404 without leaking existence.
Ids are server-generated UUIDs and owner ids are hashed before touching the filesystem, so no
user-supplied string is ever used as a path component.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

API_KEY_PREFIX = "ask_"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    task_type TEXT NOT NULL,
    target_col TEXT NOT NULL,
    active_version_id TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_models_owner ON models(owner_id, updated_at);

CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    job_id TEXT,
    model_name TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    policy_json TEXT,
    created_at REAL NOT NULL,
    UNIQUE(model_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_versions_owner ON versions(owner_id);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    model_id TEXT,
    version_id TEXT,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    step INTEGER NOT NULL DEFAULT 0,
    progress INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    result_json TEXT,
    params_json TEXT NOT NULL,
    share_token TEXT UNIQUE,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(owner_id, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL
);
CREATE INDEX IF NOT EXISTS idx_keys_owner ON api_keys(owner_id, model_id);
"""

JOB_FIELDS = {"model_id", "version_id", "status", "stage", "step", "progress", "error",
              "result_json", "started_at", "finished_at"}


def _now() -> float:
    return time.time()


def hash_key(plaintext: str) -> str:
    # API keys are 256-bit random values, so a plain fast hash is appropriate (no brute-force surface).
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, data_dir: str | os.PathLike):
        self.data_dir = Path(data_dir).resolve()
        self.artifact_root = self.data_dir / "artifacts"
        self.upload_dir = self.data_dir / "uploads"
        for d in (self.data_dir, self.artifact_root, self.upload_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "registry.sqlite3"
        self._init_lock = threading.Lock()
        with self._conn() as c:
            c.executescript(_SCHEMA)

    # ── connection ───────────────────────────────────────────────────────────
    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)  # autocommit; we BEGIN explicitly
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        return None if row is None else dict(row)

    # ── paths ────────────────────────────────────────────────────────────────
    @staticmethod
    def _owner_dir_name(owner_id: str) -> str:
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()[:24]

    def _check_id(self, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError):
            raise ValueError("Invalid id.")

    def version_dir(self, owner_id: str, model_id: str, version_id: str, create: bool = False) -> Path:
        p = self.artifact_root / self._owner_dir_name(owner_id) / self._check_id(model_id) / self._check_id(version_id)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def upload_path(self, job_id: str) -> Path:
        return self.upload_dir / f"{self._check_id(job_id)}.csv"

    # ── models ───────────────────────────────────────────────────────────────
    def create_model(self, owner_id: str, name: str, task_type: str, target_col: str,
                     model_id: Optional[str] = None) -> Dict[str, Any]:
        mid, t = (self._check_id(model_id) if model_id else str(uuid.uuid4())), _now()
        with self._conn() as c:
            c.execute("INSERT INTO models(id, owner_id, name, task_type, target_col, created_at, updated_at) "
                      "VALUES (?,?,?,?,?,?,?)", (mid, owner_id, name[:120], task_type, target_col, t, t))
        return self.get_model(owner_id, mid)  # type: ignore[return-value]

    def get_model(self, owner_id: str, model_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._row(c.execute("SELECT * FROM models WHERE id=? AND owner_id=?", (model_id, owner_id)).fetchone())

    def list_models(self, owner_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM models WHERE owner_id=? ORDER BY updated_at DESC", (owner_id,)).fetchall()
        return [dict(r) for r in rows]

    def count_models(self, owner_id: str) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM models WHERE owner_id=?", (owner_id,)).fetchone()[0]

    def latest_servable_model(self, owner_id: str) -> Optional[Dict[str, Any]]:
        """Most recently updated model of the owner that has an active version."""
        with self._conn() as c:
            return self._row(c.execute(
                "SELECT * FROM models WHERE owner_id=? AND active_version_id IS NOT NULL "
                "ORDER BY updated_at DESC LIMIT 1", (owner_id,)).fetchone())

    def delete_model(self, owner_id: str, model_id: str) -> bool:
        model = self.get_model(owner_id, model_id)
        if model is None:
            return False
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("DELETE FROM jobs WHERE model_id=? AND owner_id=?", (model_id, owner_id))
            c.execute("DELETE FROM models WHERE id=? AND owner_id=?", (model_id, owner_id))  # cascades versions, keys
            c.execute("COMMIT")
        shutil.rmtree(self.artifact_root / self._owner_dir_name(owner_id) / model_id, ignore_errors=True)
        return True

    # ── versions ─────────────────────────────────────────────────────────────
    def add_version(self, owner_id: str, model_id: str, version_id: str, job_id: Optional[str], model_name: str,
                    metrics: Dict[str, Any], summary: Dict[str, Any], activate: bool = True) -> Optional[Dict[str, Any]]:
        t = _now()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT 1 FROM models WHERE id=? AND owner_id=?", (model_id, owner_id)).fetchone() is None:
                c.execute("ROLLBACK")
                return None
            n = c.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE model_id=?", (model_id,)).fetchone()[0]
            c.execute("INSERT INTO versions(id, model_id, owner_id, version_no, job_id, model_name, metrics_json, "
                      "summary_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (version_id, model_id, owner_id, n, job_id, model_name, json.dumps(metrics), json.dumps(summary), t))
            if activate:
                c.execute("UPDATE models SET active_version_id=?, updated_at=? WHERE id=?", (version_id, t, model_id))
            else:
                c.execute("UPDATE models SET updated_at=? WHERE id=?", (t, model_id))
            c.execute("COMMIT")
        return self.get_version(owner_id, version_id)

    @staticmethod
    def _decode_version(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        d["metrics"] = json.loads(d.pop("metrics_json"))
        d["summary"] = json.loads(d.pop("summary_json"))
        pj = d.pop("policy_json")
        d["policy"] = json.loads(pj) if pj else None
        return d

    def get_version(self, owner_id: str, version_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._decode_version(c.execute(
                "SELECT * FROM versions WHERE id=? AND owner_id=?", (version_id, owner_id)).fetchone())

    def get_version_by_job(self, owner_id: str, job_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._decode_version(c.execute(
                "SELECT * FROM versions WHERE job_id=? AND owner_id=?", (job_id, owner_id)).fetchone())

    def list_versions(self, owner_id: str, model_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM versions WHERE model_id=? AND owner_id=? ORDER BY version_no DESC",
                             (model_id, owner_id)).fetchall()
        return [self._decode_version(r) for r in rows]  # type: ignore[misc]

    def active_version(self, owner_id: str, model_id: str) -> Optional[Dict[str, Any]]:
        model = self.get_model(owner_id, model_id)
        if model is None or not model["active_version_id"]:
            return None
        return self.get_version(owner_id, model["active_version_id"])

    def activate_version(self, owner_id: str, model_id: str, version_id: str) -> bool:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            ok = c.execute("SELECT 1 FROM versions WHERE id=? AND model_id=? AND owner_id=?",
                           (version_id, model_id, owner_id)).fetchone()
            if ok is None:
                c.execute("ROLLBACK")
                return False
            c.execute("UPDATE models SET active_version_id=?, updated_at=? WHERE id=? AND owner_id=?",
                      (version_id, _now(), model_id, owner_id))
            c.execute("COMMIT")
        return True

    def set_policy(self, owner_id: str, version_id: str, policy: Dict[str, Any]) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE versions SET policy_json=? WHERE id=? AND owner_id=?",
                            (json.dumps(policy), version_id, owner_id))
            return cur.rowcount == 1

    # ── jobs ─────────────────────────────────────────────────────────────────
    def create_job(self, owner_id: str, params: Dict[str, Any], model_id: Optional[str] = None) -> str:
        jid = str(uuid.uuid4())
        with self._conn() as c:
            c.execute("INSERT INTO jobs(id, owner_id, model_id, status, stage, params_json, created_at) "
                      "VALUES (?,?,?,?,?,?,?)", (jid, owner_id, model_id, "queued", "Queued", json.dumps(params), _now()))
        return jid

    def update_job(self, job_id: str, **fields: Any) -> None:
        bad = set(fields) - JOB_FIELDS
        if bad:
            raise ValueError(f"Unknown job fields: {sorted(bad)}")
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._conn() as c:
            c.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), job_id))

    @staticmethod
    def _decode_job(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        d["params"] = json.loads(d.pop("params_json"))
        rj = d.pop("result_json")
        d["result"] = json.loads(rj) if rj else None
        return d

    def get_job(self, owner_id: str, job_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._decode_job(c.execute("SELECT * FROM jobs WHERE id=? AND owner_id=?", (job_id, owner_id)).fetchone())

    def get_job_internal(self, job_id: str) -> Optional[Dict[str, Any]]:
        """No ownership check: only for the job runner, never for request handlers."""
        with self._conn() as c:
            return self._decode_job(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def jobs_with_status(self, statuses: Tuple[str, ...]) -> List[Dict[str, Any]]:
        marks = ",".join("?" for _ in statuses)
        with self._conn() as c:
            rows = c.execute(f"SELECT * FROM jobs WHERE status IN ({marks}) ORDER BY created_at", statuses).fetchall()
        return [self._decode_job(r) for r in rows]  # type: ignore[misc]

    def count_active_jobs(self, owner_id: str, max_age_sec: float = 3 * 3600) -> int:
        """Jobs in progress. Ones older than `max_age_sec` are treated as stuck and no longer count, so a
        hung job can never lock a customer out of training."""
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM jobs WHERE owner_id=? AND status IN ('queued','running') "
                             "AND created_at > ?", (owner_id, _now() - max_age_sec)).fetchone()[0]

    def claim_job(self, job_id: str) -> bool:
        """queued -> running, exactly once even if two workers race."""
        with self._conn() as c:
            cur = c.execute("UPDATE jobs SET status='running', stage='Starting', started_at=? "
                            "WHERE id=? AND status='queued'", (_now(), job_id))
            return cur.rowcount == 1

    def create_share_token(self, owner_id: str, job_id: str) -> Optional[str]:
        job = self.get_job(owner_id, job_id)
        if job is None or job["status"] != "done":
            return None
        if job.get("share_token"):
            return job["share_token"]
        token = secrets.token_urlsafe(24)
        with self._conn() as c:
            c.execute("UPDATE jobs SET share_token=? WHERE id=? AND owner_id=?", (token, job_id, owner_id))
        return token

    def revoke_share_token(self, owner_id: str, job_id: str) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE jobs SET share_token=NULL WHERE id=? AND owner_id=?", (job_id, owner_id))
            return cur.rowcount == 1

    def get_shared_result(self, token: str) -> Optional[Dict[str, Any]]:
        if not token or len(token) > 100:
            return None
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE share_token=? AND status='done'", (token,)).fetchone()
        return self._decode_job(row)

    # ── API keys ─────────────────────────────────────────────────────────────
    def create_api_key(self, owner_id: str, model_id: str, name: str) -> Optional[Tuple[Dict[str, Any], str]]:
        if self.get_model(owner_id, model_id) is None:
            return None
        plaintext = API_KEY_PREFIX + secrets.token_urlsafe(32)
        kid = str(uuid.uuid4())
        with self._conn() as c:
            c.execute("INSERT INTO api_keys(id, owner_id, model_id, name, prefix, key_hash, created_at) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (kid, owner_id, model_id, name[:80], plaintext[:12], hash_key(plaintext), _now()))
        return self._public_key(self._key_row(kid)), plaintext  # type: ignore[arg-type]

    def _key_row(self, key_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._row(c.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone())

    @staticmethod
    def _public_key(row: Dict[str, Any]) -> Dict[str, Any]:
        return {k: row[k] for k in ("id", "model_id", "name", "prefix", "created_at", "last_used_at", "revoked_at")}

    def find_api_key(self, plaintext: str) -> Optional[Dict[str, Any]]:
        if not plaintext.startswith(API_KEY_PREFIX) or len(plaintext) > 200:
            return None
        with self._conn() as c:
            row = self._row(c.execute("SELECT * FROM api_keys WHERE key_hash=? AND revoked_at IS NULL",
                                      (hash_key(plaintext),)).fetchone())
        return row

    def touch_api_key(self, key_id: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (_now(), key_id))

    def list_api_keys(self, owner_id: str, model_id: str) -> List[Dict[str, Any]]:
        """Active keys only: a revoked key is dead and is not shown as if it were usable."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM api_keys WHERE owner_id=? AND model_id=? AND revoked_at IS NULL "
                             "ORDER BY created_at DESC", (owner_id, model_id)).fetchall()
        return [self._public_key(dict(r)) for r in rows]

    def revoke_api_key(self, owner_id: str, key_id: str) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND owner_id=? AND revoked_at IS NULL",
                            (_now(), key_id, owner_id))
            return cur.rowcount == 1
