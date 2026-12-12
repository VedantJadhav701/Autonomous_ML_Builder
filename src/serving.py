"""Loads saved model versions from disk for inference, with a small LRU cache."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import joblib
import numpy as np

from src.explain import SampledExplainer
from src.store import Store


@dataclass(frozen=True)
class LoadedModel:
    version_id: str
    model_id: str
    vdir: Path
    pipeline: Any
    explainer: Any
    metadata: Dict[str, Any]


class ModelCache:
    """Versions are immutable once saved, so cached entries never go stale; only memory needs bounding."""

    def __init__(self, store: Store, max_items: int = 6):
        self.store = store
        self.max_items = max(1, max_items)
        self._items: "OrderedDict[str, LoadedModel]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, owner_id: str, version: Dict[str, Any]) -> LoadedModel:
        vid = version["id"]
        with self._lock:
            hit = self._items.get(vid)
            if hit is not None:
                self._items.move_to_end(vid)
                return hit
            vdir = self.store.version_dir(owner_id, version["model_id"], vid)
            pipeline = joblib.load(vdir / "pipeline.joblib")
            explainer = joblib.load(vdir / "explainer.joblib") if (vdir / "explainer.joblib").exists() else None
            if isinstance(explainer, SampledExplainer):
                explainer.bind(pipeline.named_steps["model"])
            metadata = json.loads((vdir / "metadata.json").read_text(encoding="utf-8"))
            loaded = LoadedModel(vid, version["model_id"], vdir, pipeline, explainer, metadata)
            self._items[vid] = loaded
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
            return loaded

    def evict_model(self, version_ids) -> None:
        with self._lock:
            for vid in version_ids:
                self._items.pop(vid, None)


def load_holdout(vdir: Path) -> Optional[Dict[str, np.ndarray]]:
    path = Path(vdir) / "holdout.npz"
    if not path.exists():
        return None
    with np.load(path, allow_pickle=False) as z:
        return {"y_idx": z["y_idx"].astype(int), "proba": z["proba"].astype(float)}
