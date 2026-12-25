"""Four-dimensional video quality control models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode


class QCCheckItem(BaseModel):
    """Single quality-control dimension measurement and pass/fail verdict."""

    model_config = ConfigDict(extra="forbid")

    dimension: Literal["duration", "black_frame", "loudness", "av_sync"]
    passed: bool
    measured_value: float
    threshold_desc: str = Field(min_length=1)
    error_code: ErrorCode | None = None


class QCReport(BaseModel):
    """Aggregated four-dimensional QC report for a rendered video."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    checks: list[QCCheckItem] = Field(default_factory=list)
