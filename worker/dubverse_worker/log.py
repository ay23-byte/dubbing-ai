"""Structured JSON logging for the worker (OPS-002).

Same shape as the API (`server/log.js`): one JSON object per line with `ts`, `level`, `service`,
`event`, plus `jobId`/`correlationId` when the record belongs to a job. That is what makes an API
request traceable end-to-end once the worker picks the job up.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any

SERVICE_NAME = "dubbing-ai-worker"

_SECRET_KEY = re.compile(r"(secret|token|key|password|authorization|cookie|credential)", re.I)
_BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.I)
_MAX_STRING = 512


def _sanitize(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        scrubbed = _BEARER.sub("Bearer [redacted]", value)
        return scrubbed if len(scrubbed) <= _MAX_STRING else scrubbed[:_MAX_STRING] + "…"
    if depth >= 4:
        return "[depth-limit]"
    if isinstance(value, BaseException):
        return {"type": type(value).__name__, "message": _sanitize(str(value), depth + 1)}
    if isinstance(value, dict):
        return {
            str(key): "[redacted]" if _SECRET_KEY.search(str(key)) else _sanitize(entry, depth + 1)
            for key, entry in value.items()
        }
    if isinstance(value, list | tuple | set):
        return [_sanitize(entry, depth + 1) for entry in list(value)[:20]]
    return _sanitize(str(value), depth + 1)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, datefmt="%Y-%m-%dT%H:%M:%S%z"),
            # Align with the API's vocabulary (debug/info/warn/error) rather than logging's "warning".
            "level": (record.levelname or "").lower().replace("warning", "warn"),
            "service": SERVICE_NAME,
            "event": getattr(record, "event", record.getMessage()),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload.update(_sanitize(fields))
        if record.exc_info:
            payload["error"] = _sanitize(record.exc_info[1])
        return json.dumps(payload, default=str)


def configure_logging(level: str = "info", stream=None) -> logging.Logger:
    logger = logging.getLogger("dubverse_worker")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_event(logger: logging.Logger, level: str, event: str, **fields: Any) -> None:
    """Emit one structured record: `log_event(log, "info", "job.claimed", jobId=..., ...)`."""
    logger.log(getattr(logging, level.upper(), logging.INFO), event, extra={"event": event, "fields": fields})
