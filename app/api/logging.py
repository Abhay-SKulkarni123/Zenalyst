"""Structured JSON request logging."""

from __future__ import annotations

import json
import logging

LOGGER_NAME = "schoolsync.request"


def get_logger() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def log_request(*, request, request_id: str, status_code: int, duration_ms: float) -> None:
    # Never log API keys, passwords, auth headers, or request bodies.
    payload = {
        "event": "http_request",
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status": status_code,
        "tenant_id": getattr(request.state, "tenant_id", None),
        "duration_ms": duration_ms,
    }
    get_logger().info(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
