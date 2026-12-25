"""Deterministic API cost estimator backed by pinned model pricing tables."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas.meta import validate_pinned_model_id


class ModelPricing(BaseModel):
    """Unit pricing (CNY) for a pinned model identifier."""

    model_config = ConfigDict(extra="forbid")

    input_per_1k_tokens: float = Field(default=0.0, ge=0.0)
    output_per_1k_tokens: float = Field(default=0.0, ge=0.0)
    per_image: float = Field(default=0.0, ge=0.0)
    per_1k_chars: float = Field(default=0.0, ge=0.0)
    per_video_sec: float = Field(default=0.0, ge=0.0)


DEFAULT_MODEL_PRICING_CNY: dict[str, ModelPricing] = {
    "doubao-1-5-pro-32k-250115": ModelPricing(
        input_per_1k_tokens=0.0008,
        output_per_1k_tokens=0.0020,
    ),
    "doubao-1-5-lite-32k-250115": ModelPricing(
        input_per_1k_tokens=0.0003,
        output_per_1k_tokens=0.0006,
    ),
    "doubao-seedream-3-0-t2i-250415": ModelPricing(per_image=0.08),
    "doubao-seedance-1-0-lite-i2v-250428": ModelPricing(per_video_sec=0.25),
    "doubao-seedance-1-0-pro-250528": ModelPricing(per_video_sec=0.50),
    "volcano-tts-zh-v1": ModelPricing(per_1k_chars=0.03),
    "volc-visual-enhance-v1": ModelPricing(per_image=0.02),
    "local-ffmpeg-v1": ModelPricing(),
    "local-ass-v1": ModelPricing(),
    "local-qc-v1": ModelPricing(),
}


class CostEstimator:
    """Offline cost estimator rejecting unpinned or unregistered model identifiers."""

    def __init__(self, pricing: Mapping[str, ModelPricing] | None = None) -> None:
        self._pricing: dict[str, ModelPricing] = dict(
            pricing if pricing is not None else DEFAULT_MODEL_PRICING_CNY
        )

    def _lookup(self, model_id: str, stage: PipelineStage) -> ModelPricing:
        pinned_id = validate_pinned_model_id(model_id, stage=stage)
        rate = self._pricing.get(pinned_id)
        if rate is None:
            raise OperatingError(
                code=ErrorCode.E1003_MODEL_UNPINNED,
                stage=stage,
                message=f"Model ID '{pinned_id}' is not registered in the pinned pricing table",
                retryable=False,
                details={"model_id": pinned_id},
            )
        return rate

    def estimate_llm_cost(
        self,
        *,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
    ) -> float:
        """Calculate CNY cost for an LLM call."""
        rate = self._lookup(model_id, PipelineStage.SCRIPT_GEN)
        cost = (max(input_tokens, 0) / 1000.0) * rate.input_per_1k_tokens + (
            max(output_tokens, 0) / 1000.0
        ) * rate.output_per_1k_tokens
        return round(cost, 6)

    def estimate_image_cost(self, *, model_id: str, image_count: int) -> float:
        """Calculate CNY cost for image generation or visual processing calls."""
        rate = self._lookup(model_id, PipelineStage.VISUAL_GEN)
        return round(max(image_count, 0) * rate.per_image, 6)

    def estimate_tts_cost(self, *, model_id: str, characters: int) -> float:
        """Calculate CNY cost for TTS synthesis based on character count."""
        rate = self._lookup(model_id, PipelineStage.TTS_AUDIO)
        return round((max(characters, 0) / 1000.0) * rate.per_1k_chars, 6)

    def estimate_video_cost(self, *, model_id: str, duration_sec: float) -> float:
        """Calculate CNY cost for video generation based on generated seconds."""
        rate = self._lookup(model_id, PipelineStage.VISUAL_GEN)
        return round(max(duration_sec, 0.0) * rate.per_video_sec, 6)

    def estimate_video_unit_budget(
        self,
        *,
        llm_model_id: str = "doubao-1-5-pro-32k-250115",
        image_model_id: str = "doubao-seedream-3-0-t2i-250415",
        tts_model_id: str = "volcano-tts-zh-v1",
        video_model_id: str = "doubao-seedance-1-0-lite-i2v-250428",
        image_count: int = 4,
        video_seconds: float = 5.0,
        narration_chars: int = 300,
    ) -> float:
        """Estimate default per-video CNY budget for read-only batch preflight checks."""
        total = (
            self.estimate_llm_cost(
                model_id=llm_model_id,
                input_tokens=2000,
                output_tokens=1000,
            )
            + self.estimate_image_cost(model_id=image_model_id, image_count=image_count)
            + self.estimate_tts_cost(model_id=tts_model_id, characters=narration_chars)
            + self.estimate_video_cost(model_id=video_model_id, duration_sec=video_seconds)
        )
        return round(total, 6)
