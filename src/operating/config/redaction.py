"""Secret redaction utilities for strings, nested containers, logs, and errors."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any

REDACTED_PLACEHOLDER = "[REDACTED]"

_SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "secret_key",
        "secret",
        "app_secret",
        "password",
        "bearer_token",
        "authorization",
        "private_key",
    }
)

_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        REDACTED_PLACEHOLDER,
    ),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), REDACTED_PLACEHOLDER),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED_PLACEHOLDER),
    (re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"), REDACTED_PLACEHOLDER),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), REDACTED_PLACEHOLDER),
    (
        re.compile(r"(?i)\b(Bearer(?:\s+|;\s*))[A-Za-z0-9._~+/=-]{8,}"),
        rf"\1{REDACTED_PLACEHOLDER}",
    ),
)


class SecretRedactor:
    """Thread-safe redactor masking registered secrets and well-known credential patterns."""

    def __init__(self, secrets: Iterable[str | None] | None = None) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()
        if secrets is not None:
            self.register(secrets)

    def register(self, secrets: Iterable[str | None]) -> None:
        """Register secret strings to be masked wherever they appear."""
        with self._lock:
            for item in secrets:
                if item and item.strip():
                    self._secrets.add(item)

    def clear(self) -> None:
        """Remove all registered secret strings."""
        with self._lock:
            self._secrets.clear()

    def _sorted_secrets(self) -> list[str]:
        with self._lock:
            return sorted(self._secrets, key=len, reverse=True)

    def contains_secret(self, text: str) -> bool:
        """Return True if `text` contains any registered secret or credential pattern."""
        for secret in self._sorted_secrets():
            if secret in text:
                return True
        return any(pattern.search(text) is not None for pattern, _ in _TOKEN_PATTERNS)

    def redact_text(self, text: str) -> str:
        """Mask all registered secrets and token patterns inside `text`."""
        result = text
        for secret in self._sorted_secrets():
            if secret in result:
                result = result.replace(secret, REDACTED_PLACEHOLDER)
        for pattern, replacement in _TOKEN_PATTERNS:
            result = pattern.sub(replacement, result)
        return result

    def redact_value(self, value: Any) -> Any:
        """Recursively mask secrets in arbitrary nested Python values."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            return self.redact_mapping(value)
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        if isinstance(value, set):
            return {self.redact_value(item) for item in value}
        return value

    def redact_mapping(self, mapping: Mapping[str, Any]) -> dict[str, Any]:
        """Recursively mask secrets in a mapping, including sensitive key values."""
        cleaned: dict[str, Any] = {}
        for key, val in mapping.items():
            key_str = str(key)
            redacted_key = self.redact_text(key_str)
            if key_str.lower() in _SENSITIVE_KEY_NAMES and isinstance(val, str) and val:
                cleaned[redacted_key] = REDACTED_PLACEHOLDER
            else:
                cleaned[redacted_key] = self.redact_value(val)
        return cleaned


_DEFAULT_REDACTOR = SecretRedactor()


def register_secrets(secrets: Iterable[str | None]) -> None:
    """Register secret values into the process-wide default redactor."""
    _DEFAULT_REDACTOR.register(secrets)


def clear_registered_secrets() -> None:
    """Clear all secrets from the process-wide default redactor."""
    _DEFAULT_REDACTOR.clear()


def redact_text(text: str, *, redactor: SecretRedactor | None = None) -> str:
    """Redact secrets from `text` using the given or default redactor."""
    active = redactor or _DEFAULT_REDACTOR
    return active.redact_text(text)


def redact_value(value: Any, *, redactor: SecretRedactor | None = None) -> Any:
    """Recursively redact secrets from `value` using the given or default redactor."""
    active = redactor or _DEFAULT_REDACTOR
    return active.redact_value(value)


def redact_mapping(
    mapping: Mapping[str, Any],
    *,
    redactor: SecretRedactor | None = None,
) -> dict[str, Any]:
    """Recursively redact secrets from `mapping` using the given or default redactor."""
    active = redactor or _DEFAULT_REDACTOR
    return active.redact_mapping(mapping)


def _contains_exposed_secret(value: Any, redactor: SecretRedactor) -> bool:
    if isinstance(value, str):
        return redactor.contains_secret(value)
    if isinstance(value, Mapping):
        return any(
            _contains_exposed_secret(k, redactor) or _contains_exposed_secret(v, redactor)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_contains_exposed_secret(item, redactor) for item in value)
    return False


def assert_no_exposed_secret(
    payload: Any,
    *,
    redactor: SecretRedactor | None = None,
) -> None:
    """Raise OperatingError(E1002_SECRET_EXPOSED) if `payload` contains an unredacted secret."""
    active = redactor or _DEFAULT_REDACTOR
    if _contains_exposed_secret(payload, active):
        from operating.config.errors import ErrorCode, OperatingError, PipelineStage

        raise OperatingError(
            code=ErrorCode.E1002_SECRET_EXPOSED,
            stage=PipelineStage.TOPIC_LOAD,
            message="Unredacted secret detected in controlled serialized payload",
            retryable=False,
            details={"guard": "assert_no_exposed_secret"},
        )
