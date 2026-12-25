"""Human review rejection reason tags and structured feedback records."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage


class RejectionReasonTag(StrEnum):
    """Standardized rejection tags feeding back into template optimization."""

    SCRIPT_INACCURATE = "SCRIPT_INACCURATE"
    COMPLIANCE_RISK = "COMPLIANCE_RISK"
    VISUAL_QUALITY = "VISUAL_QUALITY"
    VOICE_NATURALNESS = "VOICE_NATURALNESS"
    SUBTITLE_SYNC = "SUBTITLE_SYNC"
    PACING_BORING = "PACING_BORING"
    OTHER = "OTHER"


class RejectionRecord(BaseModel):
    """Human final-review rejection feedback requiring at least one standard tag."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    reviewer_id: str = Field(min_length=1)
    reviewed_at: datetime
    tags: list[RejectionReasonTag]
    comment: str = Field(min_length=1)

    @field_validator("tags", mode="after")
    @classmethod
    def _require_non_empty_tags(cls, value: list[RejectionReasonTag]) -> list[RejectionReasonTag]:
        if not value:
            raise OperatingError(
                code=ErrorCode.E8004_REJECTION_TAG_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message="RejectionRecord must contain at least one standard RejectionReasonTag",
                retryable=False,
                details={"field": "tags"},
            )
        return value
