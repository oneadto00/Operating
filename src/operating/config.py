"""Application settings, unified provider/pricing catalog, secret redaction, and logging."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["ark", "siliconflow", "custom"]
ModelKind = Literal["llm", "image", "video"]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = PROJECT_ROOT / "prompts"

REDACTED = "[REDACTED]"

# Single source of truth for provider presets and reference CNY unit pricing.
# Units: llm = CNY per 1k tokens, image = CNY per image, video = CNY per second.
_DEFAULT_UNIT_PRICE_CNY: dict[ModelKind, float] = {
    "llm": 0.002,
    "image": 0.08,
    "video": 0.40,
}

_PROVIDER_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "ark",
        "label": "火山方舟 Volcengine Ark（推荐 · 1个Key搞定脚本+Seedream+Seedance）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "signup_url": "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
        "open_models_url": "https://console.volcengine.com/ark/region:ark+cn-beijing/openManagement",
        "env_key": "ARK_API_KEY",
        "llm_models": {
            "doubao-1-5-pro-32k-250115": 0.002,
            "doubao-seed-1-6-250615": 0.002,
            "doubao-1-5-lite-32k-250115": 0.0006,
        },
        "image_models": {
            "doubao-seedream-3-0-t2i-250415": 0.08,
            "doubao-seedream-4-0-250828": 0.15,
            "doubao-seedream-4-5-251128": 0.20,
            "doubao-seedream-5-0-pro-260628": 0.25,
        },
        "video_models": {
            "doubao-seedance-1-0-pro-250528": 0.50,
            "doubao-seedance-1-0-lite-i2v-250428": 0.25,
            "doubao-seedance-1-5-pro-251215": 0.60,
        },
        "image_size": "1080x1920",
        "notes": (
            "注册实名后，在「开通管理」开通对应模型并在「API Key 管理」创建1个Key；"
            "model 框也支持直接填 ep-xxxx 推理接入点。"
        ),
    },
    {
        "id": "siliconflow",
        "label": "硅基流动 SiliconFlow（免费额度 · 免建接入点 · 30秒上手）",
        "base_url": "https://api.siliconflow.cn/v1",
        "signup_url": "https://cloud.siliconflow.cn/account/ak",
        "open_models_url": "https://cloud.siliconflow.cn/models",
        "env_key": "SILICONFLOW_API_KEY",
        "llm_models": {
            "Qwen/Qwen2.5-7B-Instruct": 0.0,
            "deepseek-ai/DeepSeek-V3": 0.004,
            "Qwen/Qwen2.5-72B-Instruct": 0.002,
        },
        "image_models": {
            "Kwai-Kolors/Kolors": 0.0,
            "black-forest-labs/FLUX.1-schnell": 0.0,
        },
        "video_models": {},
        "image_size": "720x1280",
        "notes": (
            "手机号注册即赠免费额度，无需开通单个模型，"
            "填好 API Key 即可用免费 Qwen + Kolors 跑通全流程。"
        ),
    },
    {
        "id": "custom",
        "label": "自定义 OpenAI 兼容 API（DeepSeek / OpenAI / OneAPI 等）",
        "base_url": "https://api.openai.com/v1",
        "signup_url": "",
        "open_models_url": "",
        "env_key": "AI_API_KEY",
        "llm_models": {
            "gpt-4o-mini": 0.002,
            "deepseek-chat": 0.002,
        },
        "image_models": {
            "dall-e-3": 0.08,
            "gpt-image-1": 0.08,
        },
        "video_models": {},
        "image_size": "1024x1792",
        "notes": "支持任意兼容 OpenAI /chat/completions 与 /images/generations 协议的服务。",
    },
)


def _build_presets_and_prices() -> tuple[
    dict[str, dict[str, Any]], dict[ModelKind, dict[str, float]]
]:
    presets: dict[str, dict[str, Any]] = {}
    prices: dict[ModelKind, dict[str, float]] = {"llm": {}, "image": {}, "video": {}}
    for item in _PROVIDER_CATALOG:
        llm_models: dict[str, float] = item["llm_models"]
        image_models: dict[str, float] = item["image_models"]
        video_models: dict[str, float] = item["video_models"]
        llm_list = list(llm_models)
        image_list = list(image_models)
        video_list = list(video_models)
        prices["llm"].update(llm_models)
        prices["image"].update(image_models)
        prices["video"].update(video_models)
        presets[item["id"]] = {
            "id": item["id"],
            "label": item["label"],
            "base_url": item["base_url"],
            "signup_url": item["signup_url"],
            "open_models_url": item["open_models_url"],
            "env_key": item["env_key"],
            "default_llm_model": llm_list[0] if llm_list else "",
            "llm_suggestions": llm_list,
            "default_image_model": image_list[0] if image_list else "",
            "image_suggestions": image_list,
            "default_video_model": video_list[0] if video_list else "",
            "video_suggestions": video_list,
            "supports_video": bool(video_list),
            "image_size": item["image_size"],
            "notes": item["notes"],
        }
    return presets, prices


PROVIDER_PRESETS, _MODEL_UNIT_PRICES_CNY = _build_presets_and_prices()

TTS_VOICES: list[dict[str, str]] = [
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓（温柔清晰课程女声 · 推荐）"},
    {"id": "zh-CN-YunxiNeural", "label": "云希（阳光活力科普男声）"},
    {"id": "zh-CN-YunjianNeural", "label": "云健（干练专业播音男声）"},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓伊（自然亲切女声）"},
]


def estimate_model_cost(kind: ModelKind, model: str, units: float = 1.0) -> float:
    """Estimate reference CNY cost for an LLM (per 1k tokens), image, or video (per sec) call."""
    unit_price = _MODEL_UNIT_PRICES_CNY[kind].get(model, _DEFAULT_UNIT_PRICE_CNY[kind])
    return round(max(0.0, units) * unit_price, 5)


class AppSettings(BaseSettings):
    """Runtime settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ai_provider: ProviderName = Field(default="ark", alias="AI_PROVIDER")
    ark_api_key: str = Field(default="", alias="ARK_API_KEY")
    siliconflow_api_key: str = Field(default="", alias="SILICONFLOW_API_KEY")
    ai_base_url: str = Field(default="", alias="AI_BASE_URL")
    ai_api_key: str = Field(default="", alias="AI_API_KEY")

    llm_model: str = Field(default="", alias="LLM_MODEL")
    image_model: str = Field(default="", alias="IMAGE_MODEL")
    video_model: str = Field(default="", alias="VIDEO_MODEL")

    tts_voice: str = Field(default="zh-CN-XiaoxiaoNeural", alias="TTS_VOICE")
    output_dir: str = Field(default="outputs", alias="OUTPUT_DIR")
    web_host: str = Field(default="127.0.0.1", alias="WEB_HOST")
    web_port: int = Field(default=8000, alias="WEB_PORT")

    @field_validator("ai_provider", mode="before")
    @classmethod
    def _default_provider(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return "ark"
        return value

    @field_validator("web_port", mode="before")
    @classmethod
    def _default_port(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return 8000
        return value

    def resolve_env_api_key(self, provider: ProviderName) -> str:
        """Return configured env API key for the chosen provider (empty if unset)."""
        if provider == "ark":
            return (self.ark_api_key or self.ai_api_key).strip()
        if provider == "siliconflow":
            return (self.siliconflow_api_key or self.ai_api_key).strip()
        return self.ai_api_key.strip()

    def output_root(self) -> Path:
        """Return resolved output directory path."""
        p = Path(self.output_dir)
        return p if p.is_absolute() else (PROJECT_ROOT / p)


def redact_secrets(text: str, secrets: list[str] | tuple[str, ...]) -> str:
    """Replace any known secret values in text with [REDACTED]."""
    masked = text
    for secret in secrets:
        clean = secret.strip()
        if len(clean) >= 6 and clean in masked:
            masked = masked.replace(clean, REDACTED)
    return masked


def get_logger(name: str) -> logging.Logger:
    """Return a clean stderr logger without duplicate handlers."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def load_settings() -> AppSettings:
    """Load settings from current environment and .env."""
    return AppSettings()
