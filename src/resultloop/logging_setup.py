"""JSON-lines logging (observability-design; NFR9.1, NFR9.4, NFR9.7).

One JSON object per line on standard output. Only allow-listed fields are
written, so no patient name, patient ID or file value can appear: none is on
the list (BR5.4, NFR4.2).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

ALLOWED_FIELDS: tuple[str, ...] = (
    "timestamp",
    "level",
    "event",
    "request_id",
    "method",
    "path",
    "status",
    "duration_ms",
    "mode",
    "rows_read",
    "rows_stored",
    "rows_skipped",
    "results_added",
    "results_updated",
    "rows_rejected",
    "rows_flagged",
    "outcome",
    "message",
    "error_type",
)

APP_LOGGER = "resultloop"


class JsonFormatter(logging.Formatter):
    """Formats a record as one JSON line built only from ``ALLOWED_FIELDS``.

    Our own events pass their fields in ``extra={"log_fields": {...}}``.
    Records from other loggers (Uvicorn's start-up and server errors) become
    ``event: "server"`` with their message text.
    """

    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = getattr(record, "log_fields", None) or {
            "event": "server",
            "message": record.getMessage(),
        }
        line: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname.lower(),
        }
        for key in ALLOWED_FIELDS[2:]:
            value = fields.get(key)
            if value is not None:
                line[key] = value
        line.setdefault("event", "server")
        return json.dumps(line, ensure_ascii=False, separators=(",", ":"))


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    logger.log(level, event, extra={"log_fields": {"event": event, **fields}})


def configure_logging(level_name: str) -> None:
    """Attach the JSON handler to the ``resultloop`` logger at the configured level."""
    logger = logging.getLogger(APP_LOGGER)
    logger.setLevel(level_name.upper())
    if not any(getattr(h, "_resultloop_json", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        handler._resultloop_json = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.propagate = True  # lets test capture (caplog) see the records too
