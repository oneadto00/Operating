"""Unit and contract tests for error taxonomy, pipeline stages, and secret redaction."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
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

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "observability.schema.json"

EXPECTED_STAGES = {
    "01_topic_load",
    "02_script_gen",
    "03_compliance_check",
    "04_tts_audio",
    "05_visual_gen",
    "06_subtitle_assembly",
    "07_qc_check",
    "08_publish_package",
}

EXPECTED_ERROR_CODES = {
    "E1001_ENV_MISSING",
    "E1002_SECRET_EXPOSED",
    "E1003_MODEL_UNPINNED",
    "E2001_TOPIC_UNAPPROVED",
    "E2002_SCHEMA_INVALID",
    "E2003_FORBIDDEN_WORD",
    "E2004_FACT_MISMATCH",
    "E2005_AI_LABEL_MISSING",
    "E3001_CLIENT_TIMEOUT",
    "E3002_CLIENT_RETRY_EXHAUSTED",
    "E3003_RATE_LIMITED",
    "E3004_EXTERNAL_API_ERROR",
    "E4001_SUBTITLE_INVALID",
    "E4002_FFMPEG_CMD_INVALID",
    "E4003_FFMPEG_EXEC_FAILED",
    "E4004_MEDIA_PROBE_FAILED",
    "E5001_QC_DURATION_FAIL",
    "E5002_QC_BLACKFRAME_FAIL",
    "E5003_QC_LOUDNESS_FAIL",
    "E5004_QC_AVSYNC_FAIL",
    "E6001_WORKFLOW_INVALID",
    "E6002_NODE_NOT_REGISTERED",
    "E6003_REQUIRED_INPUT_UNWIRED",
    "E6004_NODE_EXEC_FAILED",
    "E6005_COMFYUI_UNREACHABLE",
    "E7001_BATCH_MANIFEST_INVALID",
    "E7002_STAGE_RERUN_INVALID",
    "E7003_BUDGET_EXCEEDED",
    "E8001_HITL_APPROVAL_REQUIRED",
    "E8002_AUTO_PUBLISH_FORBIDDEN",
    "E8003_TEMPLATE_DIFF_UNAPPROVED",
    "E8004_REJECTION_TAG_REQUIRED",
}


@pytest.fixture(autouse=True)
def _reset_redactor() -> None:
    clear_registered_secrets()


def test_pipeline_stage_and_error_code_enums_match_data_model() -> None:
    assert {stage.value for stage in PipelineStage} == EXPECTED_STAGES
    assert {code.value for code in ErrorCode} == EXPECTED_ERROR_CODES

    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    schema_stages = set(contract["$defs"]["pipelineStage"]["enum"])
    assert {stage.value for stage in PipelineStage} == schema_stages

    code_pattern = re.compile(contract["$defs"]["errorRecord"]["properties"]["code"]["pattern"])
    for code in ErrorCode:
        assert code_pattern.fullmatch(code.value), f"Invalid error code format: {code.value}"


def test_redactor_masks_registered_secrets_and_common_token_patterns(
    dummy_secrets: dict[str, str],
) -> None:
    secret_val = dummy_secrets["ARK_API_KEY"]
    register_secrets([secret_val])

    # Dynamically construct synthetic token patterns so static secret scanners never match literals.
    synthetic_sk = "sk-" + "dummy" + "0123456789abcdefghij"
    synthetic_aws = "AKIA" + "0123456789ABCDEF"
    synthetic_bearer = "Bearer " + "DUMMY_BEARER_TOKEN_987654"
    synthetic_doubao_bearer = "Bearer;" + "DUMMY_DOUBAO_BEARER_987654"

    raw = (
        f"key={secret_val} sk={synthetic_sk} aws={synthetic_aws} "
        f"auth={synthetic_bearer} tts={synthetic_doubao_bearer}"
    )
    redacted = redact_text(raw)
    assert secret_val not in redacted
    assert synthetic_sk not in redacted
    assert synthetic_aws not in redacted
    assert "DUMMY_BEARER_TOKEN_987654" not in redacted
    assert "DUMMY_DOUBAO_BEARER_987654" not in redacted
    assert REDACTED_PLACEHOLDER in redacted


def test_redact_mapping_and_value_handle_nested_containers(
    dummy_secrets: dict[str, str],
) -> None:
    secret_a = dummy_secrets["ARK_API_KEY"]
    secret_b = dummy_secrets["FEISHU_APP_SECRET"]
    redactor = SecretRedactor([secret_a, secret_b])

    nested = {
        "headers": {"Authorization": f"Bearer {secret_a}", "X-Note": f"using {secret_b}"},
        "items": [secret_a, (secret_b, "safe-value"), {"nested_set": {secret_a, "ok"}}],
        "count": 3,
    }
    cleaned = redact_mapping(nested, redactor=redactor)
    serialized = repr(cleaned)
    assert secret_a not in serialized
    assert secret_b not in serialized
    assert REDACTED_PLACEHOLDER in serialized
    assert cleaned["count"] == 3

    cleaned_tuple = redact_value((secret_a, "visible"), redactor=redactor)
    assert isinstance(cleaned_tuple, tuple)
    assert cleaned_tuple == (REDACTED_PLACEHOLDER, "visible")


def test_operating_error_conforms_to_contract_and_redacts_secrets(
    dummy_secrets: dict[str, str],
) -> None:
    secret_val = dummy_secrets["ARK_API_KEY"]
    register_secrets([secret_val])

    err = OperatingError(
        code=ErrorCode.E3004_EXTERNAL_API_ERROR,
        stage=PipelineStage.SCRIPT_GEN,
        message=f"Ark request failed with key {secret_val}",
        retryable=True,
        details={
            "api_key": secret_val,
            "nested": [f"token={secret_val}"],
            "status_code": 502,
        },
    )

    payload = err.to_dict()
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    error_schema = contract["$defs"]["errorRecord"]

    assert set(payload.keys()) == set(error_schema["required"])
    assert payload["code"] == "E3004_EXTERNAL_API_ERROR"
    assert payload["stage"] == "02_script_gen"
    assert payload["retryable"] is True
    assert isinstance(payload["message"], str) and len(payload["message"]) > 0
    assert isinstance(payload["details"], dict)

    rendered_str = str(err)
    rendered_json = json.dumps(payload, ensure_ascii=False)
    assert secret_val not in rendered_str
    assert secret_val not in rendered_json
    assert REDACTED_PLACEHOLDER in rendered_str
    assert REDACTED_PLACEHOLDER in rendered_json


def test_assert_no_exposed_secret_raises_e1002(dummy_secrets: dict[str, str]) -> None:
    secret_val = dummy_secrets["DOUBAO_TTS_ACCESS_TOKEN"]
    register_secrets([secret_val])

    with pytest.raises(OperatingError) as exc_info:
        assert_no_exposed_secret({"raw": f"leaked {secret_val}"})

    assert exc_info.value.code == ErrorCode.E1002_SECRET_EXPOSED
    assert exc_info.value.stage == PipelineStage.TOPIC_LOAD
    assert exc_info.value.retryable is False
    assert secret_val not in str(exc_info.value)
