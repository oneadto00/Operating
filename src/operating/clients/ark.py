"""Volcengine Ark REST client for LLM script, Seedream image, and Seedance video generation."""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections.abc import Callable
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.clients.base import ClientTelemetry, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import ApprovedTopic, CourseScript, validate_pinned_model_id


class ArkScriptResult(BaseModel):
    """Typed LLM script generation result with token usage and telemetry."""

    model_config = ConfigDict(extra="forbid")

    script: CourseScript
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    telemetry: ClientTelemetry


class ArkImageResult(BaseModel):
    """Typed Seedream image generation result with binary payload and telemetry."""

    model_config = ConfigDict(extra="forbid")

    image_bytes: bytes
    mime_type: Literal["image/png", "image/jpeg"]
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    telemetry: ClientTelemetry


class ArkVideoResult(BaseModel):
    """Typed Seedance video generation result with binary payload and telemetry."""

    model_config = ConfigDict(extra="forbid")

    video_bytes: bytes
    duration_sec: float = Field(gt=0.0)
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    telemetry: ClientTelemetry


def _decode_base64_bytes(raw_b64: str, *, stage: PipelineStage, label: str) -> bytes:
    if not raw_b64 or not raw_b64.strip():
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=stage,
            message=f"Ark response returned empty base64 payload for {label}",
            retryable=False,
            details={"field": label},
        )
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=stage,
            message=f"Ark response contained malformed base64 payload for {label}",
            retryable=False,
            details={"field": label},
        ) from exc

    if not decoded:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=stage,
            message=f"Ark response decoded to empty bytes for {label}",
            retryable=False,
            details={"field": label},
        )
    return decoded


class ArkClient:
    """Pure Python client for Volcengine Ark LLM, Seedream, and Seedance APIs."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        poll_interval_sec: float = 1.0,
        max_poll_attempts: int = 30,
    ) -> None:
        register_secrets(settings.all_secret_values())
        api_key = settings.require_secret("ARK_API_KEY", stage=PipelineStage.SCRIPT_GEN)
        self._sleep_fn = sleep_fn or time.sleep
        self._poll_interval_sec = poll_interval_sec
        self._max_poll_attempts = max(1, max_poll_attempts)
        self._http = ResilientHttpClient(
            service="volcengine_ark",
            stage=PipelineStage.SCRIPT_GEN,
            base_url=settings.ark_base_url.rstrip("/"),
            timeout_sec=60.0,
            max_concurrency=settings.operating_max_concurrency,
            retry_policy=retry_policy,
            transport=transport,
            sleep_fn=sleep_fn,
            default_headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        """Close underlying HTTP client."""
        self._http.close()

    def generate_script(
        self,
        *,
        topic: ApprovedTopic,
        rendered_prompt: str,
        model_id: str,
        seed: int,
        temperature: float = 0.2,
    ) -> ArkScriptResult:
        """Generate a structured CourseScript using a pinned Ark LLM model."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.SCRIPT_GEN)
        payload, telemetry = self._http.request_json(
            "POST",
            "/chat/completions",
            json_body={
                "model": pinned_model,
                "seed": seed,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a course short-video script writer. "
                            "Respond with strict JSON matching the CourseScript schema."
                        ),
                    },
                    {"role": "user", "content": rendered_prompt},
                ],
            },
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.SCRIPT_GEN,
        )

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.SCRIPT_GEN,
                message="Ark chat completion response missing 'choices'",
                retryable=False,
            )

        message_obj = choices[0].get("message") if isinstance(choices[0], dict) else None
        raw_content = message_obj.get("content") if isinstance(message_obj, dict) else None
        if not isinstance(raw_content, str) or not raw_content.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.SCRIPT_GEN,
                message="Ark chat completion response missing message content",
                retryable=False,
            )

        try:
            script_data = json.loads(raw_content)
        except json.JSONDecodeError as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Ark script content is not valid JSON: {exc}",
                retryable=False,
            ) from exc

        if not isinstance(script_data, dict):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.SCRIPT_GEN,
                message="Ark script JSON content must be a JSON object",
                retryable=False,
            )

        script_data.setdefault("topic_id", topic.topic_id)
        try:
            script = CourseScript.model_validate(script_data)
        except ValidationError as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Ark script payload failed CourseScript schema validation: {exc}",
                retryable=False,
            ) from exc

        raw_usage = payload.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        prompt_tokens = max(0, int(usage.get("prompt_tokens", 0)))
        completion_tokens = max(0, int(usage.get("completion_tokens", 0)))
        updated_telemetry = telemetry.model_copy(
            update={
                "usage_units": {
                    "prompt_tokens": float(prompt_tokens),
                    "completion_tokens": float(completion_tokens),
                }
            }
        )
        return ArkScriptResult(
            script=script,
            model_id=pinned_model,
            seed=seed,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            telemetry=updated_telemetry,
        )

    def generate_image(
        self,
        *,
        prompt: str,
        model_id: str,
        seed: int,
        width: int = 1080,
        height: int = 1920,
    ) -> ArkImageResult:
        """Generate a keyframe image using a pinned Ark Seedream model."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.VISUAL_GEN)
        payload, telemetry = self._http.request_json(
            "POST",
            "/images/generations",
            json_body={
                "model": pinned_model,
                "prompt": prompt,
                "seed": seed,
                "size": f"{width}x{height}",
                "response_format": "b64_json",
            },
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.VISUAL_GEN,
        )

        data_items = payload.get("data")
        if (
            not isinstance(data_items, list)
            or not data_items
            or not isinstance(data_items[0], dict)
        ):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Ark Seedream response missing 'data[0]'",
                retryable=False,
            )

        item = data_items[0]
        raw_b64 = item.get("b64_json")
        image_bytes = _decode_base64_bytes(
            raw_b64 if isinstance(raw_b64, str) else "",
            stage=PipelineStage.VISUAL_GEN,
            label="b64_json",
        )
        mime_raw = item.get("mime_type", "image/png")
        mime_type: Literal["image/png", "image/jpeg"] = (
            "image/jpeg" if mime_raw == "image/jpeg" else "image/png"
        )
        actual_width = int(item.get("width", width))
        actual_height = int(item.get("height", height))

        updated_telemetry = telemetry.model_copy(update={"usage_units": {"image_count": 1.0}})
        return ArkImageResult(
            image_bytes=image_bytes,
            mime_type=mime_type,
            width=actual_width,
            height=actual_height,
            model_id=pinned_model,
            seed=seed,
            telemetry=updated_telemetry,
        )

    def generate_video(
        self,
        *,
        prompt: str,
        model_id: str,
        seed: int,
        duration_sec: int = 5,
        reference_image_bytes: bytes | None = None,
    ) -> ArkVideoResult:
        """Generate a video clip using official Volcengine Ark Seedance async task API."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.VISUAL_GEN)
        content_items: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if reference_image_bytes is not None:
            mime = (
                "image/jpeg" if reference_image_bytes.startswith(b"\xff\xd8\xff") else "image/png"
            )
            encoded_ref = base64.b64encode(reference_image_bytes).decode("ascii")
            content_items.append(
                {
                    "type": "image_url",
                    "role": "first_frame",
                    "image_url": {"url": f"data:{mime};base64,{encoded_ref}"},
                }
            )

        body: dict[str, Any] = {
            "model": pinned_model,
            "content": content_items,
            "seed": seed,
            "duration": duration_sec,
            "ratio": "9:16",
        }

        payload, telemetry = self._http.request_json(
            "POST",
            "/contents/generations/tasks",
            json_body=body,
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.VISUAL_GEN,
            timeout_sec=30.0,
        )

        status = str(payload.get("status", "")).lower()
        total_duration_ms = telemetry.duration_ms
        total_retries = telemetry.retries

        # Official Ark create-task response may return only {"id": "..."} or queued/running.
        if status in {"", "queued", "running", "pending"}:
            task_id = payload.get("id")
            if not isinstance(task_id, str) or not task_id.strip():
                raise OperatingError(
                    code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                    stage=PipelineStage.VISUAL_GEN,
                    message="Ark Seedance async response missing task 'id'",
                    retryable=False,
                )
            for _ in range(self._max_poll_attempts):
                self._sleep_fn(self._poll_interval_sec)
                poll_payload, poll_tel = self._http.request_json(
                    "GET",
                    f"/contents/generations/tasks/{task_id}",
                    model_id=pinned_model,
                    seed=seed,
                    stage=PipelineStage.VISUAL_GEN,
                    timeout_sec=30.0,
                )
                total_duration_ms += poll_tel.duration_ms
                total_retries += poll_tel.retries
                payload = poll_payload
                status = str(payload.get("status", "")).lower()
                if status == "succeeded":
                    break
                if status in {"failed", "canceled", "cancelled"}:
                    raise OperatingError(
                        code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                        stage=PipelineStage.VISUAL_GEN,
                        message=(
                            f"Ark Seedance video task '{task_id}' failed with status '{status}'"
                        ),
                        retryable=False,
                    )
            else:
                raise OperatingError(
                    code=ErrorCode.E3001_CLIENT_TIMEOUT,
                    stage=PipelineStage.VISUAL_GEN,
                    message=f"Ark Seedance video task '{task_id}' timed out during polling",
                    retryable=True,
                )

        if status != "succeeded":
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message=f"Ark Seedance returned unexpected task status: {status!r}",
                retryable=False,
            )

        content_obj = payload.get("content")
        video_url = content_obj.get("video_url") if isinstance(content_obj, dict) else None
        if isinstance(video_url, str) and video_url.strip():
            # Download presigned TOS video URL WITHOUT forwarding Ark auth headers.
            dl_resp, dl_tel = self._http.request(
                "GET",
                video_url.strip(),
                include_default_headers=False,
                model_id=pinned_model,
                seed=seed,
                stage=PipelineStage.VISUAL_GEN,
                timeout_sec=60.0,
            )
            total_duration_ms += dl_tel.duration_ms
            total_retries += dl_tel.retries
            video_bytes = dl_resp.content
            if not video_bytes:
                raise OperatingError(
                    code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                    stage=PipelineStage.VISUAL_GEN,
                    message="Ark Seedance video_url returned empty video bytes",
                    retryable=False,
                )
        else:
            raw_b64 = payload.get("video_b64")
            video_bytes = _decode_base64_bytes(
                raw_b64 if isinstance(raw_b64, str) else "",
                stage=PipelineStage.VISUAL_GEN,
                label="content.video_url",
            )

        actual_duration = float(payload.get("duration", payload.get("duration_sec", duration_sec)))
        updated_telemetry = telemetry.model_copy(
            update={
                "duration_ms": total_duration_ms,
                "retries": total_retries,
                "usage_units": {"video_seconds": actual_duration},
            }
        )
        return ArkVideoResult(
            video_bytes=video_bytes,
            duration_sec=actual_duration,
            model_id=pinned_model,
            seed=seed,
            telemetry=updated_telemetry,
        )
