"""
Persistent registry for customers' models, versions, jobs and API keys.

Metadata lives in PostgreSQL when `database_url` is given (production), otherwise in one SQLite
file under the data dir (local development). Heavy artifacts (pipelines, explainers, holdout data)
live in files under `<data_dir>/artifacts/<owner_hash>/<model_id>/<version_id>/`; with a `BlobStore`
configured, each finished version is also uploaded to object storage and re-downloaded on demand,
so a rebuilt or replaced server loses nothing. Local disk is then only a cache.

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
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.blobstore import BlobStore
from src.db import open_db
from src.monitoring.logger import get_logger
from src.monitoring import _io as monitoring_io

logger = get_logger(__name__)

API_KEY_PREFIX = "ask_"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    task_type TEXT NOT NULL,
    target_col TEXT NOT NULL,
    active_version_id TEXT,
    created_at {REAL} NOT NULL,
    updated_at {REAL} NOT NULL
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
    created_at {REAL} NOT NULL,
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
    created_at {REAL} NOT NULL,
    started_at {REAL},
    finished_at {REAL}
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
    created_at {REAL} NOT NULL,
    last_used_at {REAL},
    revoked_at {REAL}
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


COMPLETE_MARKER = "_COMPLETE"  # written last: a version dir without it is partial and not trusted


class _Mirror:
    """Uploads monitoring files that change after a version is published (alerts, recent inputs,
    feedback). Batched on a timer so a busy prediction endpoint costs one upload per file per tick."""

    def __init__(self, store: "Store", interval: float = 3.0):
        self.store, self.interval = store, interval
        self._dirty: set = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="blob-mirror", daemon=True)
        self._thread.start()

    def mark(self, path: Path) -> None:
        with self._lock:
            self._dirty.add(Path(path))

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.flush()

    def flush(self) -> None:
        with self._lock:
            batch, self._dirty = self._dirty, set()
        for path in batch:
            try:
                key = self.store._published_key(path)
                if key is not None and path.exists():
                    self.store.blobs.put_file(key, path)  # type: ignore[union-attr]
            except Exception as e:
                logger.warning(f"Could not back up {path.name} yet, will retry: {e}")
                self.mark(path)

    def close(self) -> None:
        self._stop.set()
        self.flush()


class Store:
    def __init__(self, data_dir: str | os.PathLike, database_url: Optional[str] = None,
                 blobs: Optional[BlobStore] = None):
        self.data_dir = Path(data_dir).resolve()
        self.artifact_root = self.data_dir / "artifacts"
        self.upload_dir = self.data_dir / "uploads"
        for d in (self.data_dir, self.artifact_root, self.upload_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db = open_db(database_url, self.data_dir / "registry.sqlite3")
        self.db.init_schema(_SCHEMA)
        self.blobs = blobs
        self._materialize_locks: Dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._mirror: Optional[_Mirror] = None
        if blobs is not None:
            self._mirror = _Mirror(self)
            monitoring_io.set_write_hook(self._mirror.mark)

    @classmethod
    def from_env(cls, data_dir: str | os.PathLike) -> "Store":
        """Production wiring: DATABASE_URL -> Postgres, S3_BUCKET (+ S3_*) -> durable artifacts."""
        return cls(data_dir, database_url=os.getenv("DATABASE_URL", "").strip() or None, blobs=BlobStore.from_env())

    @property
    def durable(self) -> bool:
        return self.db.dialect == "postgres" and self.blobs is not None

    def flush(self) -> None:
        """Push any pending monitoring-file backups now (called on shutdown)."""
        if self._mirror is not None:
            self._mirror.flush()

    def close(self) -> None:
        if self._mirror is not None:
            if monitoring_io._write_hook == self._mirror.mark:
                monitoring_io.set_write_hook(None)
            self._mirror.close()
        self.db.close()

    # ── connection ───────────────────────────────────────────────────────────
    def _conn(self):
        return self.db.connect()

    @staticmethod
    def _row(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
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

    def _version_key(self, owner_id: str, model_id: str, version_id: str) -> str:
        return f"artifacts/{self._owner_dir_name(owner_id)}/{self._check_id(model_id)}/{self._check_id(version_id)}"

    def version_dir(self, owner_id: str, model_id: str, version_id: str, create: bool = False) -> Path:
        """Local directory of a version. For reads, a missing/partial local copy is restored from
        object storage first (new server, wiped disk), so callers never need to care."""
        p = self.artifact_root / self._owner_dir_name(owner_id) / self._check_id(model_id) / self._check_id(version_id)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        elif self.blobs is not None:
            self._materialize(p, self._version_key(owner_id, model_id, version_id))
        return p

    def _materialize(self, path: Path, key: str) -> None:
        if (path / COMPLETE_MARKER).exists():
            return
        with self._locks_guard:
            lock = self._materialize_locks.setdefault(key, threading.Lock())
        with lock:
            if (path / COMPLETE_MARKER).exists():
                return
            if not self.blobs.exists(f"{key}/{COMPLETE_MARKER}"):  # type: ignore[union-attr]
                return  # nothing durable: still training, or never existed
            tmp = path.parent / f".{path.name}.dl-{uuid.uuid4().hex[:8]}"
            try:
                for k in self.blobs.list_keys(f"{key}/"):  # type: ignore[union-attr]
                    rel = k[len(key) + 1:]
                    if rel and not rel.endswith("/"):
                        self.blobs.get_file(k, tmp / rel)  # type: ignore[union-attr]
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    shutil.rmtree(path)  # unpublished leftovers
                os.replace(tmp, path)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)

    def _published_key(self, file_path: Path) -> Optional[str]:
        """Object key for a file inside a *published* version dir, else None."""
        try:
            rel = Path(file_path).resolve().relative_to(self.artifact_root)
        except ValueError:
            return None
        if len(rel.parts) < 4 or not (self.artifact_root / Path(*rel.parts[:3]) / COMPLETE_MARKER).exists():
            return None
        return "artifacts/" + "/".join(rel.parts)

    def publish_version_dir(self, owner_id: str, model_id: str, version_id: str) -> None:
        """Make a freshly trained version durable. Call after all files are written, before the
        registry row exists: files first, marker last, so a crash never leaves a half-version that
        looks complete. A no-op without object storage."""
        vdir = self.version_dir(owner_id, model_id, version_id, create=True)
        if self.blobs is not None:
            key = self._version_key(owner_id, model_id, version_id)
            for f in sorted(vdir.rglob("*")):
                if f.is_file() and f.name != COMPLETE_MARKER and f.suffix != ".tmp":
                    self.blobs.put_file(f"{key}/{f.relative_to(vdir).as_posix()}", f)
            self.blobs.put_bytes(f"{key}/{COMPLETE_MARKER}", b"1")
        (vdir / COMPLETE_MARKER).write_bytes(b"1")

    def discard_version_dir(self, owner_id: str, model_id: str, version_id: str) -> None:
        shutil.rmtree(self.artifact_root / self._owner_dir_name(owner_id) / self._check_id(model_id)
                      / self._check_id(version_id), ignore_errors=True)
        if self.blobs is not None:
            try:
                self.blobs.delete_prefix(self._version_key(owner_id, model_id, version_id) + "/")
            except Exception as e:
                logger.warning(f"Could not remove stored files of a discarded version: {e}")

    # ── uploads (queued training data) ───────────────────────────────────────
    def upload_path(self, job_id: str) -> Path:
        return self.upload_dir / f"{self._check_id(job_id)}.csv"

    def save_upload(self, job_id: str, data: bytes) -> None:
        self.upload_path(job_id).write_bytes(data)
        if self.blobs is not None:
            try:
                self.blobs.put_bytes(f"uploads/{self._check_id(job_id)}.csv", data)
            except Exception:
                self.upload_path(job_id).unlink(missing_ok=True)
                raise

    def load_upload(self, job_id: str) -> Optional[bytes]:
        path = self.upload_path(job_id)
        if path.exists():
            return path.read_bytes()
        if self.blobs is not None:
            return self.blobs.get_bytes(f"uploads/{self._check_id(job_id)}.csv")
        return None

    def drop_upload(self, job_id: str) -> None:
        self.upload_path(job_id).unlink(missing_ok=True)
        if self.blobs is not None:
            try:
                self.blobs.delete(f"uploads/{self._check_id(job_id)}.csv")
            except Exception as e:
                logger.warning(f"Could not remove stored upload: {e}")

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
            return c.execute("SELECT COUNT(*) FROM models WHERE owner_id=?", (owner_id,)).scalar()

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
        with self._conn() as c, c.transaction():
            c.execute("DELETE FROM jobs WHERE model_id=? AND owner_id=?", (model_id, owner_id))
            c.execute("DELETE FROM models WHERE id=? AND owner_id=?", (model_id, owner_id))  # cascades versions, keys
        shutil.rmtree(self.artifact_root / self._owner_dir_name(owner_id) / self._check_id(model_id), ignore_errors=True)
        if self.blobs is not None:
            try:
                self.blobs.delete_prefix(f"artifacts/{self._owner_dir_name(owner_id)}/{self._check_id(model_id)}/")
            except Exception as e:
                logger.warning(f"Model deleted but its stored files could not be removed yet: {e}")
        return True

    # ── versions ─────────────────────────────────────────────────────────────
    def add_version(self, owner_id: str, model_id: str, version_id: str, job_id: Optional[str], model_name: str,
                    metrics: Dict[str, Any], summary: Dict[str, Any], activate: bool = True) -> Optional[Dict[str, Any]]:
        t = _now()
        with self._conn() as c, c.transaction():
            # FOR UPDATE (Postgres) serialises concurrent version numbering for one model
            if c.execute("SELECT 1 FROM models WHERE id=? AND owner_id=?" + c.for_update, (model_id, owner_id)).fetchone() is None:
                return None
            n = c.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE model_id=?", (model_id,)).scalar()
            c.execute("INSERT INTO versions(id, model_id, owner_id, version_no, job_id, model_name, metrics_json, "
                      "summary_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (version_id, model_id, owner_id, n, job_id, model_name, json.dumps(metrics), json.dumps(summary), t))
            if activate:
                c.execute("UPDATE models SET active_version_id=?, updated_at=? WHERE id=?", (version_id, t, model_id))
            else:
                c.execute("UPDATE models SET updated_at=? WHERE id=?", (t, model_id))
        return self.get_version(owner_id, version_id)

    @staticmethod
    def _decode_version(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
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
        with self._conn() as c, c.transaction():
            ok = c.execute("SELECT 1 FROM versions WHERE id=? AND model_id=? AND owner_id=?",
                           (version_id, model_id, owner_id)).fetchone()
            if ok is None:
                return False
            c.execute("UPDATE models SET active_version_id=?, updated_at=? WHERE id=? AND owner_id=?",
                      (version_id, _now(), model_id, owner_id))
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
    def _decode_job(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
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
                             "AND created_at > ?", (owner_id, _now() - max_age_sec)).scalar()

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
