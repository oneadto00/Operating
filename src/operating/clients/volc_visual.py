"""Volcengine Visual Intelligence REST client for image enhancement and safety checks."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from operating.clients.base import ClientTelemetry, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import validate_pinned_model_id


class VolcVisualResult(BaseModel):
    """Typed visual processing result with output image bytes and telemetry."""

    model_config = ConfigDict(extra="forbid")

    image_bytes: bytes
    operation: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    telemetry: ClientTelemetry


class VolcVisualClient:
    """Pure Python client for Volcengine Visual Intelligence enhancement and safety checks."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        base_url: str = "https://visual.volcengineapi.com",
        transport: httpx.BaseTransport | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        register_secrets(settings.all_secret_values())
        self._access_key = settings.require_secret(
            "VOLC_VISUAL_ACCESS_KEY",
            stage=PipelineStage.VISUAL_GEN,
        )
        self._secret_key = settings.require_secret(
            "VOLC_VISUAL_SECRET_KEY",
            stage=PipelineStage.VISUAL_GEN,
        )
        self._region = settings.volc_visual_region
        self._http = ResilientHttpClient(
            service="volc_visual",
            stage=PipelineStage.VISUAL_GEN,
            base_url=base_url.rstrip("/"),
            timeout_sec=60.0,
            max_concurrency=settings.operating_max_concurrency,
            retry_policy=retry_policy,
            transport=transport,
            sleep_fn=sleep_fn,
            default_headers={"Content-Type": "application/json"},
        )

    def close(self) -> None:
        """Close underlying HTTP client."""
        self._http.close()

    def _sign_request(self, operation: str, payload_digest: str) -> dict[str, str]:
        signature = hmac.new(
            self._secret_key.encode("utf-8"),
            f"{self._region}:{operation}:{payload_digest}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return {
            "X-Volc-Access-Key": self._access_key,
            "X-Volc-Region": self._region,
            "X-Volc-Signature": signature,
        }

    def process_visual(
        self,
        *,
        image_bytes: bytes,
        model_id: str,
        seed: int,
        operation: Literal["enhance", "safety_check"],
        params: dict[str, str | int | float] | None = None,
    ) -> VolcVisualResult:
        """Apply a pinned Volcengine Visual Intelligence operation to image bytes."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.VISUAL_GEN)
        if not image_bytes:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.VISUAL_GEN,
                message="VolcVisualClient requires non-empty input image_bytes",
                retryable=False,
            )

        encoded_image = base64.b64encode(image_bytes).decode("ascii")
        digest = hashlib.sha256(image_bytes).hexdigest()
        auth_headers = self._sign_request(operation, digest)

        payload, telemetry = self._http.request_json(
            "POST",
            f"/v1/visual/{operation}",
            json_body={
                "model_id": pinned_model,
                "seed": seed,
                "operation": operation,
                "region": self._region,
                "image_b64": encoded_image,
                "params": dict(params or {}),
            },
            headers=auth_headers,
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.VISUAL_GEN,
        )

        if operation == "safety_check" and payload.get("safe") is False:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual safety_check rejected the generated image",
                retryable=False,
            )

        raw_b64 = payload.get("image_b64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual response missing 'image_b64'",
                retryable=False,
            )
        try:
            output_bytes = base64.b64decode(raw_b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual response contained malformed base64 image",
                retryable=False,
            ) from exc

        if not output_bytes:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual decoded image bytes are empty",
                retryable=False,
            )

        updated_telemetry = telemetry.model_copy(update={"usage_units": {"image_count": 1.0}})
        return VolcVisualResult(
            image_bytes=output_bytes,
            operation=str(payload.get("operation", operation)),
            model_id=pinned_model,
            seed=seed,
            telemetry=updated_telemetry,
        )
