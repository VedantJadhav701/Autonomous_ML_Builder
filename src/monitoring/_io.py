"""Small helpers for per-model monitoring files: atomic writes and per-path locks."""
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

_locks: Dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


_write_hook: Optional[Callable[[Path], None]] = None


def set_write_hook(fn: Optional[Callable[[Path], None]]) -> None:
    """Called after every successful write; the Store uses it to back files up to object storage."""
    global _write_hook
    _write_hook = fn


def path_lock(path: Path) -> threading.RLock:
    key = str(Path(path).resolve())
    with _locks_guard:
        if key not in _locks:
            _locks[key] = threading.RLock()
        return _locks[key]


def read_json(path: Path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError):
        return default  # a corrupt monitoring file must never take down predictions


def write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, path)
    hook = _write_hook
    if hook is not None:
        try:
            hook(path)
        except Exception:
            pass  # backup trouble must never break a prediction
