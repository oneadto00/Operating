"""Observability, step execution metrics, and meta.json contract models."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas.compliance import AIGeneratedDisclosure, ComplianceReport
from operating.core.schemas.qc import QCReport

_UNPINNED_MODEL_PATTERN = re.compile(r"(?i)(^latest$|[:/_-]latest$|^default$|^auto$)")


def validate_pinned_model_id(
    model_id: str,
    *,
    stage: PipelineStage = PipelineStage.SCRIPT_GEN,
) -> str:
    """Validate that a model identifier is non-empty and not a floating alias."""
    if not isinstance(model_id, str) or not model_id.strip():
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=stage,
            message="Model ID must be a non-empty pinned version identifier",
            retryable=False,
            details={"model_id": str(model_id)},
        )
    cleaned = model_id.strip()
    if _UNPINNED_MODEL_PATTERN.search(cleaned):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=stage,
            message=f"Model ID '{cleaned}' uses a forbidden floating alias",
            retryable=False,
            details={"model_id": cleaned},
        )
    return cleaned


class StepExecutionMetric(BaseModel):
    """Per-stage execution telemetry, pinned model ID, seed, retries, and cost."""

    model_config = ConfigDict(extra="forbid")

    stage: PipelineStage
    model_id: str
    seed: int = Field(ge=0)
    params: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = Field(ge=0)
    retries: int = Field(default=0, ge=0)
    cost_cny: float = Field(default=0.0, ge=0.0)
    status: Literal["ok", "failed", "skipped"]
    error_code: ErrorCode | None = None

    @field_validator("model_id", mode="before")
    @classmethod
    def _check_pinned_model_id(cls, value: Any) -> str:
        return validate_pinned_model_id(str(value) if value is not None else "")


class MetaRecord(BaseModel):
    """Canonical meta.json schema for pipeline observability, reproducibility, and costs."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    task_id: str = Field(min_length=1)
    batch_id: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    topic_title: str = Field(min_length=1)
    template_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    steps: list[StepExecutionMetric]
    total_duration_ms: int = Field(ge=0)
    total_retries: int = Field(ge=0)
    total_cost_cny: float = Field(ge=0.0)
    compliance_result: ComplianceReport
    qc_result: QCReport | None = None
    ai_disclosure: AIGeneratedDisclosure
    created_at: datetime
