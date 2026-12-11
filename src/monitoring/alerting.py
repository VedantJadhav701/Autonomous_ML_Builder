import os
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests

from src.monitoring._io import path_lock, read_json, write_json
from src.monitoring.logger import get_logger

logger = get_logger(__name__)

MAX_HISTORY = 50
ALERT_WINDOW_SEC = 60  # cooldown per (scope, title)
_last_sent: Dict[Tuple[str, str], float] = {}


class AlertManager:
    """Alerts for ONE model version: persisted history (for the UI), spam suppression, optional webhook."""

    def __init__(self, directory: Path, label: str = ""):
        self.path = Path(directory) / "alerts.json"
        self.label = label

    def get_history(self) -> List[Dict[str, Any]]:
        return read_json(self.path, [])

    def send_alert(self, title: str, message: str, level: str = "WARNING") -> bool:
        """Records and dispatches an alert. Returns False when suppressed by the cooldown."""
        now = time.time()
        scope = (str(self.path), title)
        with path_lock(self.path):
            if now - _last_sent.get(scope, 0.0) < ALERT_WINDOW_SEC:
                logger.debug(f"Suppressing redundant alert '{title}' within {ALERT_WINDOW_SEC}s window.")
                return False
            _last_sent[scope] = now
            history = read_json(self.path, [])
            history.append({"timestamp": now, "title": title, "message": message, "level": level})
            write_json(self.path, history[-MAX_HISTORY:])

        full_msg = f"[{level}] {title}: {message}"
        (logger.critical if level == "CRITICAL" else logger.warning)(full_msg)

        webhook = os.getenv("ALERT_WEBHOOK_URL")
        if webhook:
            try:
                requests.post(webhook, json={"text": full_msg, "title": title, "level": level,
                                             "system": "Autonomous_ML_Builder", "scope": self.label,
                                             "timestamp": now}, timeout=5)
            except Exception as e:
                logger.error(f"Failed to send webhook alert: {e}")
        return True
