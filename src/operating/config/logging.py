"""Structured JSON Lines logging with mandatory secret redaction."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, TextIO

from operating.config.redaction import SecretRedactor, redact_text, register_secrets

_OPERATING_HANDLER_ATTR = "_operating_jsonl_handler"


class RedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from message arguments and standard extra fields."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor

    def _redact(self, text: str) -> str:
        return redact_text(text, redactor=self._redactor)

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        record.msg = self._redact(rendered)
        record.args = ()

        for attr in ("stage", "task_id", "error_code"):
            val = getattr(record, attr, None)
            if val is not None:
                setattr(record, attr, self._redact(str(val)))
        return True


class JsonLinesFormatter(logging.Formatter):
    """Format log records as single-line JSON matching observability.schema.json."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor

    def _redact(self, text: str) -> str:
        return redact_text(text, redactor=self._redactor)

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat().replace("+00:00", "Z")
        stage = getattr(record, "stage", None)
        task_id = getattr(record, "task_id", None)
        error_code = getattr(record, "error_code", None)

        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "logger": record.name,
            "stage": self._redact(str(stage)) if stage is not None else None,
            "task_id": self._redact(str(task_id)) if task_id is not None else None,
            "error_code": self._redact(str(error_code)) if error_code is not None else None,
            "message": self._redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = self._redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    level: str = "INFO",
    stream: TextIO | None = None,
    secrets: Iterable[str | None] | None = None,
) -> logging.Logger:
    """Configure root JSON Lines logging with mandatory secret redaction."""
    if secrets is not None:
        register_secrets(secrets)

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    # Remove previously installed Operating JSONL handlers to avoid duplicate emissions.
    for existing in list(root_logger.handlers):
        if getattr(existing, _OPERATING_HANDLER_ATTR, False):
            root_logger.removeHandler(existing)

    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setLevel(numeric_level)
    handler.setFormatter(JsonLinesFormatter())
    handler.addFilter(RedactingFilter())
    setattr(handler, _OPERATING_HANDLER_ATTR, True)
    root_logger.addHandler(handler)
    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Return a standard library logger for structured JSONL output."""
    return logging.getLogger(name)
