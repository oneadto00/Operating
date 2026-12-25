"""Environment-backed runtime settings with SecretStr isolation and .env.example sync."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import REDACTED_PLACEHOLDER, register_secrets

_SECRET_FIELD_NAMES: tuple[str, ...] = (
    "ark_api_key",
    "doubao_tts_access_token",
    "volc_visual_access_key",
    "volc_visual_secret_key",
    "feishu_app_secret",
)


class OperatingSettings(BaseSettings):
    """Runtime settings strictly mirroring every key in repository root `.env.example`."""

    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    # --- Runtime & Logging ---
    operating_env: Literal["dev", "test", "prod"] = "dev"
    operating_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    operating_max_concurrency: int = Field(default=4, ge=1, le=64)
    operating_daily_budget_cny: float = Field(default=200.0, gt=0.0)

    # --- ComfyUI HTTP API ---
    comfyui_base_url: str = "http://127.0.0.1:8188"
    comfyui_timeout_seconds: float = Field(default=300.0, gt=0.0)

    # --- Volcengine Ark ---
    ark_api_key: SecretStr | None = None
    ark_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"

    # --- Doubao Speech TTS ---
    doubao_tts_app_id: str | None = None
    doubao_tts_access_token: SecretStr | None = None
    doubao_tts_cluster: str = "volcano_tts"

    # --- Volcengine Visual Intelligence ---
    volc_visual_access_key: SecretStr | None = None
    volc_visual_secret_key: SecretStr | None = None
    volc_visual_region: str = "cn-north-1"

    # --- Feishu Open API ---
    feishu_app_id: str | None = None
    feishu_app_secret: SecretStr | None = None
    feishu_bitable_app_token: str | None = None
    feishu_topics_table_id: str | None = None
    feishu_reviews_table_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_empty_string_env_values(cls, data: Any) -> Any:
        """Drop empty/whitespace env values (e.g. copied .env.example) so defaults apply cleanly."""
        if not isinstance(data, dict):
            return data
        cleaned: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, str) and not value.strip():
                continue
            if isinstance(value, SecretStr) and not value.get_secret_value().strip():
                continue
            cleaned[key] = value
        return cleaned

    @field_validator(
        "ark_api_key",
        "doubao_tts_access_token",
        "volc_visual_access_key",
        "volc_visual_secret_key",
        "feishu_app_secret",
        mode="before",
    )
    @classmethod
    def _empty_secret_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value

    @field_validator(
        "doubao_tts_app_id",
        "feishu_app_id",
        "feishu_bitable_app_token",
        "feishu_topics_table_id",
        "feishu_reviews_table_id",
        mode="before",
    )
    @classmethod
    def _empty_optional_str_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @classmethod
    def env_field_names(cls) -> set[str]:
        """Return the uppercase environment variable names expected by OperatingSettings."""
        return {field_name.upper() for field_name in cls.model_fields}

    def all_secret_values(self) -> list[str]:
        """Return non-empty plaintext values of configured secrets for redactor registration."""
        values: list[str] = []
        for field_name in _SECRET_FIELD_NAMES:
            secret_obj = getattr(self, field_name)
            if isinstance(secret_obj, SecretStr):
                raw = secret_obj.get_secret_value()
                if raw:
                    values.append(raw)
        return values

    def safe_summary(self) -> dict[str, Any]:
        """Return a JSON-serializable summary with all secret fields redacted."""
        summary: dict[str, Any] = {}
        for field_name in self.__class__.model_fields:
            value = getattr(self, field_name)
            if field_name in _SECRET_FIELD_NAMES:
                summary[field_name] = (
                    REDACTED_PLACEHOLDER
                    if isinstance(value, SecretStr) and value.get_secret_value()
                    else None
                )
            else:
                summary[field_name] = value
        return summary

    def require_secret(
        self,
        env_name: str,
        *,
        stage: PipelineStage = PipelineStage.TOPIC_LOAD,
    ) -> str:
        """Return a required secret value or raise OperatingError(E1001_ENV_MISSING)."""
        normalized = env_name.strip().lower()
        upper_name = env_name.strip().upper()
        if normalized not in _SECRET_FIELD_NAMES:
            raise OperatingError(
                code=ErrorCode.E1001_ENV_MISSING,
                stage=stage,
                message=f"Unknown secret environment variable: {upper_name}",
                retryable=False,
                details={"env_var": upper_name},
            )
        secret_obj = getattr(self, normalized)
        if not isinstance(secret_obj, SecretStr) or not secret_obj.get_secret_value():
            raise OperatingError(
                code=ErrorCode.E1001_ENV_MISSING,
                stage=stage,
                message=f"Required secret environment variable '{upper_name}' is not set",
                retryable=False,
                details={"env_var": upper_name},
            )
        return secret_obj.get_secret_value()


def load_settings(env_file: str | Path | None = None) -> OperatingSettings:
    """Load and validate settings from environment (and optional explicit env_file)."""
    try:
        if env_file is None:
            settings = OperatingSettings()
        else:
            settings = OperatingSettings(_env_file=Path(env_file))  # type: ignore[call-arg]
    except ValidationError as exc:
        invalid_fields = [
            ".".join(str(part) for part in err.get("loc", ())) for err in exc.errors()
        ]
        raise OperatingError(
            code=ErrorCode.E1001_ENV_MISSING,
            stage=PipelineStage.TOPIC_LOAD,
            message=(f"Invalid environment configuration for fields: {', '.join(invalid_fields)}"),
            retryable=False,
            details={"invalid_fields": invalid_fields},
        ) from exc

    register_secrets(settings.all_secret_values())
    return settings


def discover_default_env_file(search_dir: Path | None = None) -> Path | None:
    """Locate a local `.env` file in `search_dir`, current working directory, or repo root."""
    if search_dir is not None:
        candidate = search_dir / ".env"
        return candidate if candidate.is_file() else None

    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[3] / ".env"):
        if candidate.is_file():
            return candidate
    return None


def load_runtime_settings(
    env_file: str | Path | None = None,
    *,
    search_dir: Path | None = None,
) -> OperatingSettings:
    """Load settings for runtime entrypoints, auto-discovering local `.env` when outside pytest."""
    if env_file is not None:
        return load_settings(env_file=env_file)
    if search_dir is not None:
        return load_settings(env_file=discover_default_env_file(search_dir))
    if "PYTEST_CURRENT_TEST" in os.environ:
        return load_settings(env_file=None)
    return load_settings(env_file=discover_default_env_file())
