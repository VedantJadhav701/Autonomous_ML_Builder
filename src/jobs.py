"""
Persistent background job runner.

Job state lives in the Store (SQLite), not in memory, so it survives restarts:
- the uploaded CSV is saved to disk before the job is queued;
- on startup, jobs that were `running` when the process died are marked failed (we do not auto-retry:
  a job that crashed the server would crash it again), and jobs that were still `queued` are re-submitted.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict

from src.monitoring.logger import get_logger
from src.store import Store
from src.training import STAGE_LABELS, TOTAL_STEPS, TrainingError, json_default

logger = get_logger(__name__)

# runner(store, job_id, owner_id, csv_bytes, params, on_stage) -> result dict
Runner = Callable[[Store, str, str, bytes, Dict[str, Any], Callable[[int], None]], Dict[str, Any]]

INTERRUPTED = "Training was interrupted by a server restart. Please start it again."


class JobManager:
    def __init__(self, store: Store, runner: Runner, max_workers: int = 1):
        self.store = store
        self.runner = runner
        self.pool = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="train")

    def submit(self, job_id: str) -> None:
        self.pool.submit(self._execute, job_id)

    def recover(self) -> Dict[str, int]:
        """Call once at startup, before accepting requests."""
        failed = requeued = 0
        for job in self.store.jobs_with_status(("running",)):
            self.store.update_job(job["id"], status="failed", error=INTERRUPTED, progress=-1)
            self._drop_upload(job["id"])
            failed += 1
        for job in self.store.jobs_with_status(("queued",)):
            if self.store.load_upload(job["id"]) is not None:
                self.submit(job["id"])
                requeued += 1
            else:
                self.store.update_job(job["id"], status="failed", error="Upload was lost. Please start again.", progress=-1)
                failed += 1
        if failed or requeued:
            logger.warning(f"Job recovery: {failed} interrupted job(s) marked failed, {requeued} re-queued.")
        return {"failed": failed, "requeued": requeued}

    def shutdown(self, wait: bool = False) -> None:
        self.pool.shutdown(wait=wait, cancel_futures=True)

    # ── internals ────────────────────────────────────────────────────────────
    def _drop_upload(self, job_id: str) -> None:
        try:
            self.store.drop_upload(job_id)
        except OSError:
            pass

    def _execute(self, job_id: str) -> None:
        store = self.store
        if not store.claim_job(job_id):  # someone else has it, or it was cancelled
            return
        job = store.get_job_internal(job_id)
        if job is None:
            return

        def on_stage(idx: int) -> None:
            store.update_job(job_id, stage=STAGE_LABELS[idx], step=idx + 1, progress=int(idx / TOTAL_STEPS * 100))

        try:
            csv_bytes = store.load_upload(job_id)
            if csv_bytes is None:
                raise TrainingError("Upload was lost. Please start again.")
            result = self.runner(store, job_id, job["owner_id"], csv_bytes, job["params"], on_stage)
            store.update_job(job_id, status="done", stage="Complete", step=TOTAL_STEPS, progress=100,
                             model_id=result.get("model_id"), version_id=result.get("version_id"),
                             result_json=json.dumps(result, default=json_default), finished_at=_now())
        except TrainingError as e:
            logger.warning(f"Job {job_id[:8]} rejected: {e}")
            store.update_job(job_id, status="failed", error=str(e), progress=-1, finished_at=_now())
        except Exception as e:
            logger.error(f"Job {job_id[:8]} failed: {e}", exc_info=True)
            store.update_job(job_id, status="failed", error=f"Training failed: {e}", progress=-1, finished_at=_now())
        finally:
            self._drop_upload(job_id)


def _now() -> float:
    import time
    return time.time()
