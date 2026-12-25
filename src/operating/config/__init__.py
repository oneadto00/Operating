"""Public exports for operating.config."""

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import (
    JsonLinesFormatter,
    RedactingFilter,
    configure_logging,
    get_logger,
)
from operating.config.redaction import (
    REDACTED_PLACEHOLDER,
    SecretRedactor,
    assert_no_exposed_secret,
    clear_registered_secrets,
    redact_mapping,
    redact_text,
    redact_value,
    register_secrets,
)
from operating.config.settings import (
    OperatingSettings,
    discover_default_env_file,
    load_runtime_settings,
    load_settings,
)

__all__ = [
    "REDACTED_PLACEHOLDER",
    "ErrorCode",
    "JsonLinesFormatter",
    "OperatingError",
    "OperatingSettings",
    "PipelineStage",
    "RedactingFilter",
    "SecretRedactor",
    "assert_no_exposed_secret",
    "clear_registered_secrets",
    "configure_logging",
    "discover_default_env_file",
    "get_logger",
    "load_runtime_settings",
    "load_settings",
    "redact_mapping",
    "redact_text",
    "redact_value",
    "register_secrets",
]
