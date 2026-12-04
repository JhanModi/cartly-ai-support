"""Structured JSON logging to stdout.

Every request produces exactly one `event: "request"` line. A few other events
(startup warnings, warm-ups, upstream auth failures) get their own lines.

Every log line is PII-redacted, always (one-way: "[EMAIL]"), whatever provider
trust says: logs are kept longer and read by more people than any request.
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import datetime, timezone

from gateway.pii import DEFAULT_DETECTORS, Detector, redact_obj_one_way, redact_one_way

_logger = logging.getLogger("gateway")
_detectors: tuple[Detector, ...] = DEFAULT_DETECTORS

_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}


def setup_logging() -> None:
    if _logger.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False


def configure_log_redaction(detectors: tuple[Detector, ...]) -> None:
    """Use the configured detectors (built-ins + custom patterns) for log redaction."""
    global _detectors
    _detectors = detectors


def log_event(level: str, event: str, fields: dict) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": level,
        "event": event,
        **redact_obj_one_way(fields, _detectors),
    }
    _logger.log(_LEVELS[level], json.dumps(record, separators=(",", ":"), default=str))


def log_request(fields: dict) -> None:
    log_event("info", "request", fields)


def log_exception(request_id: str) -> None:
    """Log an unexpected exception server-side only. The traceback is redacted too:
    exception messages can carry request text."""
    tb = redact_one_way(traceback.format_exc(), _detectors)
    log_event("error", "unhandled_exception", {"request_id": request_id, "traceback": tb})
