"""Unified pipeline stage enum, error code taxonomy, and redacting exception base."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from operating.config.redaction import redact_mapping, redact_text


class PipelineStage(StrEnum):
    """Canonical pipeline stages from approved topic load through publish package."""

    TOPIC_LOAD = "01_topic_load"
    SCRIPT_GEN = "02_script_gen"
    COMPLIANCE_CHECK = "03_compliance_check"
    TTS_AUDIO = "04_tts_audio"
    VISUAL_GEN = "05_visual_gen"
    SUBTITLE_ASSEMBLY = "06_subtitle_assembly"
    QC_CHECK = "07_qc_check"
    PUBLISH_PACKAGE = "08_publish_package"


class ErrorCode(StrEnum):
    """Unified E1xxx-E8xxx error code taxonomy across all Operating layers."""

    # E1xxx: Configuration, environment, secret safety, and model pinning
    E1001_ENV_MISSING = "E1001_ENV_MISSING"
    E1002_SECRET_EXPOSED = "E1002_SECRET_EXPOSED"
    E1003_MODEL_UNPINNED = "E1003_MODEL_UNPINNED"

    # E2xxx: Input validation, schema, compliance, fact verification, and AI disclosure
    E2001_TOPIC_UNAPPROVED = "E2001_TOPIC_UNAPPROVED"
    E2002_SCHEMA_INVALID = "E2002_SCHEMA_INVALID"
    E2003_FORBIDDEN_WORD = "E2003_FORBIDDEN_WORD"
    E2004_FACT_MISMATCH = "E2004_FACT_MISMATCH"
    E2005_AI_LABEL_MISSING = "E2005_AI_LABEL_MISSING"

    # E3xxx: External client timeouts, retries, rate limiting, and upstream errors
    E3001_CLIENT_TIMEOUT = "E3001_CLIENT_TIMEOUT"
    E3002_CLIENT_RETRY_EXHAUSTED = "E3002_CLIENT_RETRY_EXHAUSTED"
    E3003_RATE_LIMITED = "E3003_RATE_LIMITED"
    E3004_EXTERNAL_API_ERROR = "E3004_EXTERNAL_API_ERROR"

    # E4xxx: Subtitles, FFmpeg commands/execution, and media probing
    E4001_SUBTITLE_INVALID = "E4001_SUBTITLE_INVALID"
    E4002_FFMPEG_CMD_INVALID = "E4002_FFMPEG_CMD_INVALID"
    E4003_FFMPEG_EXEC_FAILED = "E4003_FFMPEG_EXEC_FAILED"
    E4004_MEDIA_PROBE_FAILED = "E4004_MEDIA_PROBE_FAILED"

    # E5xxx: Four-dimensional QC failures
    E5001_QC_DURATION_FAIL = "E5001_QC_DURATION_FAIL"
    E5002_QC_BLACKFRAME_FAIL = "E5002_QC_BLACKFRAME_FAIL"
    E5003_QC_LOUDNESS_FAIL = "E5003_QC_LOUDNESS_FAIL"
    E5004_QC_AVSYNC_FAIL = "E5004_QC_AVSYNC_FAIL"

    # E6xxx: ComfyUI nodes, workflow validation, and connectivity
    E6001_WORKFLOW_INVALID = "E6001_WORKFLOW_INVALID"
    E6002_NODE_NOT_REGISTERED = "E6002_NODE_NOT_REGISTERED"
    E6003_REQUIRED_INPUT_UNWIRED = "E6003_REQUIRED_INPUT_UNWIRED"
    E6004_NODE_EXEC_FAILED = "E6004_NODE_EXEC_FAILED"
    E6005_COMFYUI_UNREACHABLE = "E6005_COMFYUI_UNREACHABLE"

    # E7xxx: Batch manifests, stage reruns, and budget guardrails
    E7001_BATCH_MANIFEST_INVALID = "E7001_BATCH_MANIFEST_INVALID"
    E7002_STAGE_RERUN_INVALID = "E7002_STAGE_RERUN_INVALID"
    E7003_BUDGET_EXCEEDED = "E7003_BUDGET_EXCEEDED"

    # E8xxx: Human-in-the-loop gates, auto-publish bans, template diffs, rejection tags
    E8001_HITL_APPROVAL_REQUIRED = "E8001_HITL_APPROVAL_REQUIRED"
    E8002_AUTO_PUBLISH_FORBIDDEN = "E8002_AUTO_PUBLISH_FORBIDDEN"
    E8003_TEMPLATE_DIFF_UNAPPROVED = "E8003_TEMPLATE_DIFF_UNAPPROVED"
    E8004_REJECTION_TAG_REQUIRED = "E8004_REJECTION_TAG_REQUIRED"


class OperatingError(Exception):
    """Structured exception carrying error code, stage, retryability, and redacted details."""

    def __init__(
        self,
        code: ErrorCode,
        stage: PipelineStage,
        message: str,
        retryable: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.stage = stage
        self.message = redact_text(message)
        self.retryable = retryable
        self.details: dict[str, Any] = redact_mapping(details) if details is not None else {}
        super().__init__(self.__str__())

    def to_dict(self) -> dict[str, Any]:
        """Serialize to the observability.schema.json errorRecord structure."""
        return {
            "code": self.code.value,
            "stage": self.stage.value,
            "message": redact_text(self.message),
            "retryable": self.retryable,
            "details": redact_mapping(self.details),
        }

    def __str__(self) -> str:
        return f"[{self.code.value}][{self.stage.value}] {redact_text(self.message)}"
