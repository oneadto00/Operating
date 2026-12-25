"""Unit and contract tests for JSON Lines structured logging with secret redaction."""

from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import configure_logging, get_logger
from operating.config.redaction import REDACTED_PLACEHOLDER, clear_registered_secrets

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "observability.schema.json"


def test_jsonl_logging_outputs_valid_single_line_contract_records(
    dummy_secrets: dict[str, str],
) -> None:
    clear_registered_secrets()
    secret_val = dummy_secrets["ARK_API_KEY"]
    stream = io.StringIO()

    configure_logging(level="INFO", stream=stream, secrets=[secret_val])
    logger = get_logger("operating.test.jsonl")
    logger.info(
        "dispatching request with %s",
        secret_val,
        extra={
            "stage": PipelineStage.TOPIC_LOAD.value,
            "task_id": "task-001",
            "error_code": None,
        },
    )

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1

    record = json.loads(lines[0])
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    log_schema = contract["$defs"]["jsonLogRecord"]

    for req_key in log_schema["required"]:
        assert req_key in record
    for expected_key in (
        "timestamp",
        "level",
        "logger",
        "stage",
        "task_id",
        "error_code",
        "message",
    ):
        assert expected_key in record

    # Valid ISO-8601 timestamp
    parsed_ts = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
    assert parsed_ts.tzinfo is not None

    assert record["level"] == "INFO"
    assert record["logger"] == "operating.test.jsonl"
    assert record["stage"] == "01_topic_load"
    assert record["task_id"] == "task-001"
    assert record["error_code"] is None
    assert secret_val not in lines[0]
    assert REDACTED_PLACEHOLDER in record["message"]


def test_jsonl_logging_redacts_secrets_in_extras_and_exceptions(
    dummy_secrets: dict[str, str],
) -> None:
    clear_registered_secrets()
    secret_val = dummy_secrets["VOLC_VISUAL_SECRET_KEY"]
    stream = io.StringIO()

    configure_logging(level="DEBUG", stream=stream, secrets=[secret_val])
    logger = get_logger("operating.test.exc")

    try:
        raise OperatingError(
            code=ErrorCode.E3001_CLIENT_TIMEOUT,
            stage=PipelineStage.VISUAL_GEN,
            message=f"timeout with {secret_val}",
            retryable=True,
            details={"secret_key": secret_val},
        )
    except OperatingError as exc:
        logger.error(
            "failed stage",
            exc_info=exc,
            extra={
                "stage": exc.stage.value,
                "task_id": f"bad-{secret_val}",
                "error_code": exc.code.value,
            },
        )

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    assert secret_val not in lines[0]

    record = json.loads(lines[0])
    assert record["level"] == "ERROR"
    assert record["stage"] == "05_visual_gen"
    assert record["error_code"] == "E3001_CLIENT_TIMEOUT"
    assert REDACTED_PLACEHOLDER in record["task_id"]
    assert "exception" in record
    assert secret_val not in record["exception"]
