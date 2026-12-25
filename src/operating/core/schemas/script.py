"""Course script, scene storyboard, fact claims, and subtitle segment models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage


class FactClaim(BaseModel):
    """Explicit factual claim in a script referencing a verified CourseFactRef."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1)
    claim_text: str = Field(min_length=1)


class SceneShot(BaseModel):
    """Single storyboard shot in a course short-video script."""

    model_config = ConfigDict(extra="forbid")

    scene_index: int = Field(ge=1)
    narration: str = Field(min_length=1)
    visual_prompt: str = Field(min_length=1)
    estimated_duration_sec: float = Field(gt=0.0)
    media_type: Literal["image", "video"]


class CourseScript(BaseModel):
    """Structured course short-video script with storyboard scenes and fact claims."""

    model_config = ConfigDict(extra="forbid")

    topic_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    hook: str = Field(min_length=1)
    scenes: list[SceneShot] = Field(min_length=1)
    fact_claims: list[FactClaim] = Field(default_factory=list)
    caption_summary: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_consecutive_scene_indices(self) -> CourseScript:
        expected = list(range(1, len(self.scenes) + 1))
        actual = [scene.scene_index for scene in self.scenes]
        if actual != expected:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"SceneShot scene_index values must be consecutive 1..{len(self.scenes)}, "
                    f"got {actual}"
                ),
                retryable=False,
                details={"actual_indices": actual, "expected_indices": expected},
            )
        return self


class SubtitleSegment(BaseModel):
    """Timed subtitle cue shared across TTS clients and ASS media generation."""

    model_config = ConfigDict(extra="forbid")

    index: int
    start_sec: float
    end_sec: float
    text: str

    @model_validator(mode="before")
    @classmethod
    def _validate_subtitle_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        index = data.get("index")
        start_sec = data.get("start_sec")
        end_sec = data.get("end_sec")
        text = data.get("text")

        if not isinstance(index, int) or isinstance(index, bool) or index < 1:
            raise OperatingError(
                code=ErrorCode.E4001_SUBTITLE_INVALID,
                stage=PipelineStage.SUBTITLE_ASSEMBLY,
                message=f"SubtitleSegment index must be an integer >= 1, got {index!r}",
                retryable=False,
                details={"index": index},
            )
        if not isinstance(start_sec, (int, float)) or isinstance(start_sec, bool) or start_sec < 0:
            raise OperatingError(
                code=ErrorCode.E4001_SUBTITLE_INVALID,
                stage=PipelineStage.SUBTITLE_ASSEMBLY,
                message=f"SubtitleSegment start_sec must be >= 0.0, got {start_sec!r}",
                retryable=False,
                details={"start_sec": start_sec},
            )
        if (
            not isinstance(end_sec, (int, float))
            or isinstance(end_sec, bool)
            or end_sec <= start_sec
        ):
            raise OperatingError(
                code=ErrorCode.E4001_SUBTITLE_INVALID,
                stage=PipelineStage.SUBTITLE_ASSEMBLY,
                message=(
                    f"SubtitleSegment end_sec ({end_sec!r}) must be > start_sec ({start_sec!r})"
                ),
                retryable=False,
                details={"start_sec": start_sec, "end_sec": end_sec},
            )
        if not isinstance(text, str) or not text.strip():
            raise OperatingError(
                code=ErrorCode.E4001_SUBTITLE_INVALID,
                stage=PipelineStage.SUBTITLE_ASSEMBLY,
                message="SubtitleSegment text must be a non-empty string",
                retryable=False,
                details={"index": index},
            )

        cleaned = dict(data)
        cleaned["text"] = text.strip()
        return cleaned
