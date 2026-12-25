"""Approved topic and authoritative course fact reference models."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage


class CourseFactRef(BaseModel):
    """Authoritative fact entry extracted from verified course materials."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1)
    source_doc: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    keywords: list[str] = Field(default_factory=list)


class ApprovedTopic(BaseModel):
    """Human-approved course short-video topic entering the production pipeline."""

    model_config = ConfigDict(extra="forbid")

    topic_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    target_audience: str = Field(min_length=1)
    target_duration_sec: int = Field(default=45, ge=15, le=180)
    visual_style: str = Field(min_length=1)
    approval_status: Literal["approved"]
    approved_by: str = Field(min_length=1)
    approved_at: datetime
    course_facts: list[CourseFactRef] = Field(min_length=1)

    @field_validator("approval_status", mode="before")
    @classmethod
    def _require_approved_status(cls, value: Any) -> Any:
        if value != "approved":
            raise OperatingError(
                code=ErrorCode.E2001_TOPIC_UNAPPROVED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Topic requires human approval ('approved'), got {value!r}",
                retryable=False,
                details={"approval_status": str(value)},
            )
        return value

    @field_validator("approved_by", mode="before")
    @classmethod
    def _require_human_approver(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise OperatingError(
                code=ErrorCode.E2001_TOPIC_UNAPPROVED,
                stage=PipelineStage.TOPIC_LOAD,
                message="Topic must specify a non-empty human approver in 'approved_by'",
                retryable=False,
                details={"field": "approved_by"},
            )
        return value.strip()


def validate_approved_topic(data: ApprovedTopic | Mapping[str, Any]) -> ApprovedTopic:
    """Validate an incoming topic payload and enforce human approval."""
    if isinstance(data, ApprovedTopic):
        return data
    return ApprovedTopic.model_validate(dict(data))
