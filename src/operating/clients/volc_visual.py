"""Volcengine Visual Intelligence OpenAPI V4 (CVProcess) client with HMAC-SHA256 signing."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlencode, urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from operating.clients.base import ClientTelemetry, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import validate_pinned_model_id

_CV_ACTION = "CVProcess"
_CV_VERSION = "2022-08-31"
_CV_SERVICE = "cv"


class VolcVisualResult(BaseModel):
    """Typed visual processing result with output image bytes and telemetry."""

    model_config = ConfigDict(extra="forbid")

    image_bytes: bytes
    operation: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    telemetry: ClientTelemetry


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


class VolcVisualClient:
    """Pure Python client for Volcengine Visual Intelligence (OpenAPI V4 CVProcess)."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        base_url: str = "https://visual.volcengineapi.com",
        transport: httpx.BaseTransport | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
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
        self._base_url = base_url.rstrip("/")
        self._host = urlparse(self._base_url).netloc or "visual.volcengineapi.com"
        self._now_fn = now_fn or (lambda: datetime.now(tz=UTC))
        self._http = ResilientHttpClient(
            service="volc_visual",
            stage=PipelineStage.VISUAL_GEN,
            base_url=self._base_url,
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

    def _sign_v4_request(
        self,
        *,
        method: str,
        canonical_uri: str,
        query_params: dict[str, str],
        body_bytes: bytes,
    ) -> dict[str, str]:
        """Compute Volcengine OpenAPI V4 HMAC-SHA256 Authorization and X-Date headers."""
        now_utc = self._now_fn().astimezone(UTC)
        x_date = now_utc.strftime("%Y%m%dT%H%M%SZ")
        short_date = x_date[:8]
        content_sha256 = hashlib.sha256(body_bytes).hexdigest()
        canonical_query = urlencode(sorted(query_params.items()))

        signed_headers_map = {
            "content-type": "application/json",
            "host": self._host,
            "x-content-sha256": content_sha256,
            "x-date": x_date,
        }
        canonical_headers = "".join(f"{k}:{v}\n" for k, v in sorted(signed_headers_map.items()))
        signed_headers = ";".join(sorted(signed_headers_map.keys()))

        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                content_sha256,
            ]
        )
        credential_scope = f"{short_date}/{self._region}/{_CV_SERVICE}/request"
        string_to_sign = "\n".join(
            [
                "HMAC-SHA256",
                x_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )

        k_date = _hmac_sha256(self._secret_key.encode("utf-8"), short_date)
        k_region = _hmac_sha256(k_date, self._region)
        k_service = _hmac_sha256(k_region, _CV_SERVICE)
        k_signing = _hmac_sha256(k_service, "request")
        signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        authorization = (
            f"HMAC-SHA256 Credential={self._access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return {
            "Content-Type": "application/json",
            "Host": self._host,
            "X-Date": x_date,
            "X-Content-Sha256": content_sha256,
            "Authorization": authorization,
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
        """Apply a pinned Volcengine Visual Intelligence CVProcess operation to image bytes."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.VISUAL_GEN)
        if not image_bytes:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.VISUAL_GEN,
                message="VolcVisualClient requires non-empty input image_bytes",
                retryable=False,
            )

        encoded_image = base64.b64encode(image_bytes).decode("ascii")
        extra_params = dict(params or {})
        req_key = str(extra_params.pop("req_key", f"{pinned_model}:{operation}"))
        body_dict: dict[str, Any] = {
            "req_key": req_key,
            "binary_data_base64": [encoded_image],
            "seed": seed,
            **extra_params,
        }
        body_bytes = json.dumps(body_dict, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        query_params = {"Action": _CV_ACTION, "Version": _CV_VERSION}
        auth_headers = self._sign_v4_request(
            method="POST",
            canonical_uri="/",
            query_params=query_params,
            body_bytes=body_bytes,
        )

        payload, telemetry = self._http.request_json(
            "POST",
            "/",
            content=body_bytes,
            params=query_params,
            headers=auth_headers,
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.VISUAL_GEN,
        )

        resp_meta = payload.get("ResponseMetadata")
        if isinstance(resp_meta, dict) and resp_meta.get("Error"):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message=f"Volcengine Visual OpenAPI error: {resp_meta['Error']}",
                retryable=False,
            )

        business_code = payload.get("code")
        if business_code is not None and business_code != 10000:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message=(
                    f"Volcengine Visual returned error code={business_code!r}: "
                    f"{payload.get('message', 'unknown')}"
                ),
                retryable=False,
                details={"code": business_code},
            )

        raw_data = payload.get("data")
        data_obj: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        if operation == "safety_check" and (
            data_obj.get("safe") is False or payload.get("safe") is False
        ):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual safety_check rejected the generated image",
                retryable=False,
            )

        raw_binary = data_obj.get("binary_data_base64")
        raw_b64: str = ""
        if isinstance(raw_binary, list) and raw_binary and isinstance(raw_binary[0], str):
            raw_b64 = raw_binary[0]
        elif isinstance(raw_binary, str):
            raw_b64 = raw_binary

        if not raw_b64.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.VISUAL_GEN,
                message="Volcengine Visual response missing 'data.binary_data_base64'",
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
            operation=operation,
            model_id=pinned_model,
            seed=seed,
            telemetry=updated_telemetry,
        )
