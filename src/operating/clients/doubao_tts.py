"""Doubao Speech TTS v1 REST client returning audio bytes and SubtitleSegment timestamps."""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Callable
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.clients.base import ClientTelemetry, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import SubtitleSegment, validate_pinned_model_id

_SENTENCE_END_PUNCT = frozenset("。！？；!?;")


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


def _parse_frontend_segments(
    raw_frontend: Any,
    *,
    duration_sec: float | None,
) -> list[SubtitleSegment]:
    """Parse OpenSpeech `addition.frontend` unitTson words into sentence SubtitleSegments."""
    if isinstance(raw_frontend, str):
        try:
            frontend_obj = json.loads(raw_frontend)
        except json.JSONDecodeError as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message=f"Doubao TTS addition.frontend is not valid JSON: {exc}",
                retryable=False,
            ) from exc
    elif isinstance(raw_frontend, dict):
        frontend_obj = raw_frontend
    else:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=PipelineStage.TTS_AUDIO,
            message="Doubao TTS response missing 'addition.frontend' timestamp alignment",
            retryable=False,
        )

    raw_words = frontend_obj.get("words") if isinstance(frontend_obj, dict) else None
    if not isinstance(raw_words, list) or not raw_words:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=PipelineStage.TTS_AUDIO,
            message="Doubao TTS addition.frontend missing non-empty 'words' array",
            retryable=False,
        )

    word_items: list[tuple[str, float, float]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        word_text = str(item.get("text", item.get("word", "")))
        if not word_text:
            continue
        try:
            start_raw = float(item["start_time"])
            end_raw = float(item["end_time"])
        except (KeyError, TypeError, ValueError) as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message=f"Doubao TTS word entry missing numeric start_time/end_time: {exc}",
                retryable=False,
            ) from exc
        word_items.append((word_text, start_raw, end_raw))

    if not word_items:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=PipelineStage.TTS_AUDIO,
            message="Doubao TTS addition.frontend contained no usable word timestamps",
            retryable=False,
        )

    max_end_raw = max(end for _, _, end in word_items)
    # ByteDance unitTson reports timestamps in seconds or ms depending on endpoint/voice.
    is_ms = bool(duration_sec and duration_sec > 0.0 and max_end_raw > duration_sec * 1.5)
    scale = 0.001 if is_ms else 1.0

    grouped: list[tuple[float, float, str]] = []
    buf_text: list[str] = []
    buf_start: float | None = None
    buf_end: float = 0.0

    for word_text, start_raw, end_raw in word_items:
        start_s = max(0.0, round(start_raw * scale, 3))
        end_s = max(start_s + 0.01, round(end_raw * scale, 3))
        if buf_start is None:
            buf_start = start_s
        buf_text.append(word_text)
        buf_end = max(buf_end, end_s)

        stripped = word_text.strip()
        if stripped and (stripped[-1] in _SENTENCE_END_PUNCT or "\n" in word_text):
            merged = "".join(buf_text).strip()
            if merged:
                grouped.append((buf_start, max(buf_end, buf_start + 0.01), merged))
            buf_text = []
            buf_start = None
            buf_end = 0.0

    if buf_text and buf_start is not None:
        merged = "".join(buf_text).strip()
        if merged:
            grouped.append((buf_start, max(buf_end, buf_start + 0.01), merged))

    if not grouped:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=PipelineStage.TTS_AUDIO,
            message="Doubao TTS failed to build non-empty subtitle segments",
            retryable=False,
        )

    try:
        return [
            SubtitleSegment(index=idx, start_sec=start_s, end_sec=end_s, text=seg_text)
            for idx, (start_s, end_s, seg_text) in enumerate(grouped, start=1)
        ]
    except (ValidationError, OperatingError) as exc:
        raise OperatingError(
            code=ErrorCode.E3004_EXTERNAL_API_ERROR,
            stage=PipelineStage.TTS_AUDIO,
            message=f"Doubao TTS produced invalid subtitle segments: {exc}",
            retryable=False,
        ) from exc


class DoubaoTTSClient:
    """Pure Python client for Doubao OpenSpeech TTS v1 synthesis with unitTson timestamps."""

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
        self._access_token = access_token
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

        reqid = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"{pinned_model}:{voice_id}:{seed}:{cleaned_text}")
        )
        payload, telemetry = self._http.request_json(
            "POST",
            "",
            json_body={
                "app": {
                    "appid": self._app_id,
                    "token": self._access_token,
                    "cluster": self._cluster,
                },
                "user": {
                    "uid": f"operating-{seed}",
                },
                "audio": {
                    "voice_type": voice_id,
                    "encoding": "wav",
                    "speed_ratio": speed,
                },
                "request": {
                    "reqid": reqid,
                    "text": cleaned_text,
                    "text_type": "plain",
                    "operation": "query",
                    "with_frontend": 1,
                    "frontend_type": "unitTson",
                },
            },
            model_id=pinned_model,
            seed=seed,
            stage=PipelineStage.TTS_AUDIO,
        )

        business_code = payload.get("code")
        if business_code != 3000:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message=(
                    f"Doubao TTS API returned error code={business_code!r}: "
                    f"{payload.get('message', 'unknown')}"
                ),
                retryable=False,
                details={"code": business_code},
            )

        raw_b64 = payload.get("data")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TTS_AUDIO,
                message="Doubao TTS response missing base64 audio 'data'",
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

        raw_addition = payload.get("addition")
        addition: dict[str, Any] = raw_addition if isinstance(raw_addition, dict) else {}
        duration_sec_parsed: float | None = None
        raw_dur = addition.get("duration")
        if raw_dur is not None:
            try:
                dur_ms = float(raw_dur)
                if dur_ms > 0.0:
                    duration_sec_parsed = round(dur_ms / 1000.0, 3)
            except (TypeError, ValueError):
                duration_sec_parsed = None

        segments = _parse_frontend_segments(
            addition.get("frontend"),
            duration_sec=duration_sec_parsed,
        )
        duration_sec = (
            duration_sec_parsed if duration_sec_parsed is not None else segments[-1].end_sec
        )

        audio_fmt_raw = payload.get("audio_format", "wav")
        audio_format: Literal["wav", "mp3"] = "mp3" if audio_fmt_raw == "mp3" else "wav"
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
