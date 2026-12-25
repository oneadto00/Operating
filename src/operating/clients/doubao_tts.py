"""Doubao Speech TTS REST client returning audio bytes and SubtitleSegment timestamps."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.clients.base import ClientTelemetry, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import SubtitleSegment, validate_pinned_model_id


class DoubaoTTSResult(BaseModel):
    """Typed Doubao TTS synthesis output with audio bytes, timestamps, and telemetry."""

    model_config = ConfigDict(extra="forbid")

    audio_bytes: bytes
    audio_format: Literal["wav", "mp3"]
    duration_sec: float = Field(gt=0.0)
    segments: list[SubtitleSegment] = Field(min_length=1)
    char_count: int = Field(ge=0)
    model_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    telemetry: ClientTelemetry


class DoubaoTTSClient:
    """Pure Python client for Doubao Speech TTS synthesis with word/sentence timestamps."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        base_url: str = "https://openspeech.bytedance.com/api/v1/tts",
        transport: httpx.BaseTransport | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        register_secrets(settings.all_secret_values())
        access_token = settings.require_secret(
            "DOUBAO_TTS_ACCESS_TOKEN",
            stage=PipelineStage.TTS_AUDIO,
        )
        if not settings.doubao_tts_app_id:
            raise OperatingError(
                code=ErrorCode.E1001_ENV_MISSING,
                stage=PipelineStage.TTS_AUDIO,
                message="Required environment variable 'DOUBAO_TTS_APP_ID' is not set",
                retryable=False,
                details={"env_var": "DOUBAO_TTS_APP_ID"},
            )
        self._app_id = settings.doubao_tts_app_id
        self._cluster = settings.doubao_tts_cluster
        self._http = ResilientHttpClient(
            service="doubao_tts",
            stage=PipelineStage.TTS_AUDIO,
            base_url=base_url.rstrip("/"),
            timeout_sec=60.0,
            max_concurrency=settings.operating_max_concurrency,
            retry_policy=retry_policy,
            transport=transport,
            sleep_fn=sleep_fn,
            default_headers={
                "Authorization": f"Bearer;{access_token}",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        """Close underlying HTTP client."""
        self._http.close()

    def synthesize(
        self,
        *,
        text: str,
        voice_id: str,
        model_id: str,
        seed: int,
        speed: float = 1.0,
    ) -> DoubaoTTSResult:
        """Synthesize Chinese course narration audio and aligned SubtitleSegment cues."""
        pinned_model = validate_pinned_model_id(model_id, stage=PipelineStage.TTS_AUDIO)
        cleaned_text = text.strip()
        if not cleaned_text:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS synthesis text must be non-empty",
                retryable=False,
            )

        payload, telemetry = self._http.request_json(
            "POST",
            "",
            json_body={
                "app": {
                    "appid": self._app_id,
                    "cluster": self._cluster,
                },
                "audio": {
                    "voice_type": voice_id,
                    "encoding": "wav",
                    "speed_ratio": speed,
                },
                "request": {
                    "model_id": pinned_model,
                    "seed": seed,
                    "text": cleaned_text,
                    "with_frontend": 1,
                    "frontend_type": "unitTson",
                },
            },
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.TTS_AUDIO,
        )

        raw_b64 = payload.get("audio_b64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS response missing 'audio_b64'",
                retryable=False,
            )
        try:
            audio_bytes = base64.b64decode(raw_b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS response contained malformed base64 audio",
                retryable=False,
            ) from exc

        if not audio_bytes:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS decoded audio bytes are empty",
                retryable=False,
            )

        raw_segments = payload.get("segments")
        if not isinstance(raw_segments, list) or not raw_segments:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS response missing aligned subtitle 'segments'",
                retryable=False,
            )

        try:
            segments = [SubtitleSegment.model_validate(item) for item in raw_segments]
        except (ValidationError, OperatingError) as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message=f"Doubao TTS returned invalid subtitle segments: {exc}",
                retryable=False,
            ) from exc

        audio_fmt_raw = payload.get("audio_format", "wav")
        audio_format: Literal["wav", "mp3"] = "mp3" if audio_fmt_raw == "mp3" else "wav"
        duration_sec = float(payload.get("duration_sec", segments[-1].end_sec))
        char_count = len(cleaned_text)
        updated_telemetry = telemetry.model_copy(
            update={"usage_units": {"characters": float(char_count)}}
        )

        return DoubaoTTSResult(
            audio_bytes=audio_bytes,
            audio_format=audio_format,
            duration_sec=duration_sec,
            segments=segments,
            char_count=char_count,
            model_id=pinned_model,
            seed=seed,
            telemetry=updated_telemetry,
        )
