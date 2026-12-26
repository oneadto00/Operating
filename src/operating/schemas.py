"""Pydantic v2 domain models shared across workflow core, CLI batch, and Web API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from operating.config import PROVIDER_PRESETS, ProviderName


class RuntimeAPIConfig(BaseModel):
    """Per-request or .env-resolved API & generation configuration."""

    model_config = ConfigDict(extra="ignore")

    provider: ProviderName = "ark"
    api_key: str = ""
    base_url: str = ""
    llm_model: str = ""
    image_model: str = ""
    video_model: str = ""
    visual_mode: Literal["ken_burns", "seedance"] = "ken_burns"
    tts_engine: Literal["edge", "macos", "offline"] = "edge"
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    offline_demo: bool = False
    seed: int = Field(default=42, ge=0)

    def resolved(self, env_api_key: str = "") -> RuntimeAPIConfig:
        """Fill blank URL/model fields from PROVIDER_PRESETS and optional env key."""
        preset = PROVIDER_PRESETS[self.provider]
        return self.model_copy(
            update={
                "api_key": (self.api_key or env_api_key).strip(),
                "base_url": (self.base_url or preset["base_url"]).strip().rstrip("/"),
                "llm_model": (self.llm_model or preset["default_llm_model"]).strip(),
                "image_model": (self.image_model or preset["default_image_model"]).strip(),
                "video_model": (self.video_model or preset["default_video_model"]).strip(),
                "tts_voice": (self.tts_voice or "zh-CN-XiaoxiaoNeural").strip(),
            }
        )

    def safe_summary(self) -> dict[str, object]:
        """Return metadata-safe config dict guaranteed to omit api_key."""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "llm_model": self.llm_model,
            "image_model": self.image_model,
            "video_model": self.video_model if self.visual_mode == "seedance" else "",
            "visual_mode": self.visual_mode,
            "tts_engine": self.tts_engine,
            "tts_voice": self.tts_voice,
            "offline_demo": self.offline_demo,
            "seed": self.seed,
        }


class TopicInput(BaseModel):
    """User topic input entering the short-video workflow."""

    title: str = Field(min_length=2, max_length=120)
    audience: str = Field(default="想用 AI 提升效率的职场人与大学生", min_length=2, max_length=120)
    visual_style: str = Field(
        default="现代科技感扁平插画，蓝紫渐变柔和布光，极简高级",
        min_length=2,
        max_length=200,
    )
    duration_seconds: int = Field(default=25, ge=10, le=90)
    scene_count: int = Field(default=4, ge=2, le=8)
    selling_points: list[str] = Field(default_factory=list)

    @field_validator("selling_points", mode="before")
    @classmethod
    def _clean_points(cls, value: object) -> list[str]:
        if isinstance(value, str):
            return [line.strip() for line in value.splitlines() if line.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []


class SceneItem(BaseModel):
    """Single storyboard scene with narration and visual generation prompt."""

    scene_index: int = Field(ge=1)
    narration: str = Field(min_length=2, max_length=300)
    visual_prompt: str = Field(min_length=2, max_length=800)
    estimated_duration_sec: float = Field(default=6.0, gt=0.5, le=30.0)


class CourseScript(BaseModel):
    """Structured multi-scene script produced by LLM (editable by human before rendering)."""

    title: str = Field(min_length=2, max_length=120)
    hook: str = Field(default="", max_length=200)
    caption_summary: str = Field(default="", max_length=500)
    scenes: list[SceneItem] = Field(min_length=1, max_length=10)
    forbidden_hits: list[str] = Field(default_factory=list)


class SubtitleCue(BaseModel):
    """Single timed caption segment for ASS/SRT/PNG burning."""

    index: int = Field(ge=1)
    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(gt=0.0)
    text: str = Field(min_length=1)


class StepMetric(BaseModel):
    """Execution telemetry for one pipeline stage."""

    step: str
    model: str
    duration_ms: int = Field(ge=0)
    cost_cny: float = Field(default=0.0, ge=0.0)
    detail: str = ""


class QCCheckItem(BaseModel):
    """Single quality check dimension outcome."""

    name: str
    passed: bool
    value: str
    threshold: str


class QCReport(BaseModel):
    """Four-dimensional video quality check report."""

    passed: bool
    checks: list[QCCheckItem]


class VideoResult(BaseModel):
    """Complete output package returned after video production."""

    run_id: str
    created_at: str
    status: Literal["completed", "failed"] = "completed"
    topic: TopicInput
    script: CourseScript
    config_summary: dict[str, object]
    video_url: str
    cover_url: str
    ass_url: str
    srt_url: str
    copy_url: str
    meta_url: str
    scene_images: list[str] = Field(default_factory=list)
    duration_sec: float = Field(ge=0.0)
    total_cost_cny: float = Field(ge=0.0)
    total_duration_ms: int = Field(ge=0)
    steps: list[StepMetric] = Field(default_factory=list)
    qc: QCReport
    ai_disclosure: str = "本视频由AI辅助生成，内容仅供参考"
    error: str | None = None
