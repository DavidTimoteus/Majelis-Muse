"""Structured, redacted local event log — no request bodies or credentials."""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_PATH: Path = Path(__file__).parent.parent / "data" / "app.log"
_logger: logging.Logger | None = None


def _logger_for() -> logging.Logger:
    global _logger
    if _logger is None:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("majelis.audit")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        _logger = logger
    return _logger


def log_event(event: str, **fields: object) -> None:
    """Write one JSON line with UTC time and bounded, safe fields."""
    payload = {
        "time": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "event": event,
    }
    for key, value in fields.items():
        if value is None or key not in {"room_id", "account_id", "status", "count"}:
            continue  # allowlist only: bodies/secrets can never enter the log
        payload[key] = str(value)[:200]
    _logger_for().info(json.dumps(payload, ensure_ascii=False))
