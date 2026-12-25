"""Pure text/JSON parsers for ffprobe, ffmpeg blackdetect, and loudnorm outputs."""

from __future__ import annotations

import json
import re
from typing import Any, NoReturn

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage

_BLACKDETECT_RE = re.compile(
    r"black_start:(?P<start>\d+(?:\.\d+)?)\s+"
    r"black_end:(?P<end>\d+(?:\.\d+)?)\s+"
    r"black_duration:(?P<duration>\d+(?:\.\d+)?)"
)

_JSON_BLOCK_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


class BlackInterval(BaseModel):
    """Single detected black-frame interval reported by FFmpeg blackdetect."""

    model_config = ConfigDict(extra="forbid")

    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(ge=0.0)
    duration_sec: float = Field(ge=0.0)


class MediaProbeStats(BaseModel):
    """Typed media probe measurements consumed by the 4-dimension QC engine."""

    model_config = ConfigDict(extra="forbid")

    video_duration_sec: float = Field(ge=0.0)
    audio_duration_sec: float = Field(ge=0.0)
    video_start_time_sec: float = 0.0
    audio_start_time_sec: float = 0.0
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float = Field(gt=0.0)
    black_intervals: list[BlackInterval] = Field(default_factory=list)
    integrated_lufs: float
    true_peak_dbtp: float


def _raise_probe_error(message: str, details: dict[str, Any] | None = None) -> NoReturn:
    raise OperatingError(
        code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
        stage=PipelineStage.QC_CHECK,
        message=message,
        retryable=True,
        details=details or {},
    )


def _parse_frame_rate(raw_rate: Any) -> float:
    if not isinstance(raw_rate, str) or not raw_rate.strip():
        _raise_probe_error("Missing or invalid video stream frame rate")
    text = str(raw_rate).strip()
    try:
        if "/" in text:
            num_s, den_s = text.split("/", 1)
            num = float(num_s)
            den = float(den_s)
            if den <= 0.0:
                _raise_probe_error(f"Non-positive frame rate denominator: {text}")
            return num / den
        return float(text)
    except ValueError as exc:
        raise OperatingError(
            code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
            stage=PipelineStage.QC_CHECK,
            message=f"Unable to parse frame rate '{text}'",
            retryable=True,
            details={"r_frame_rate": text},
        ) from exc


def _parse_float_field(value: Any, field_name: str, *, default: float | None = None) -> float:
    if value is None:
        if default is not None:
            return default
        _raise_probe_error(f"Missing required numeric field '{field_name}' in ffprobe output")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise OperatingError(
            code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
            stage=PipelineStage.QC_CHECK,
            message=f"Invalid numeric value for '{field_name}': {value!r}",
            retryable=True,
            details={"field": field_name},
        ) from exc


def parse_ffprobe_json(raw_json: str) -> dict[str, float | int]:
    """Parse ffprobe JSON output into typed video/audio stream metrics."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise OperatingError(
            code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
            stage=PipelineStage.QC_CHECK,
            message=f"Malformed ffprobe JSON output: {exc}",
            retryable=True,
        ) from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("streams"), list):
        _raise_probe_error("ffprobe JSON missing 'streams' array")

    streams: list[Any] = payload["streams"]
    video_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"),
        None,
    )
    audio_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"),
        None,
    )

    if video_stream is None:
        _raise_probe_error("ffprobe JSON contains no video stream")
    if audio_stream is None:
        _raise_probe_error("ffprobe JSON contains no audio stream")

    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    fallback_dur = fmt.get("duration") if isinstance(fmt, dict) else None

    video_dur = _parse_float_field(
        video_stream.get("duration", fallback_dur),
        "video.duration",
    )
    audio_dur = _parse_float_field(
        audio_stream.get("duration", fallback_dur),
        "audio.duration",
    )
    video_start = _parse_float_field(
        video_stream.get("start_time"),
        "video.start_time",
        default=0.0,
    )
    audio_start = _parse_float_field(
        audio_stream.get("start_time"),
        "audio.start_time",
        default=0.0,
    )

    width_raw = video_stream.get("width")
    height_raw = video_stream.get("height")
    if not isinstance(width_raw, int) or not isinstance(height_raw, int):
        _raise_probe_error("ffprobe video stream missing integer width/height")

    fps = _parse_frame_rate(video_stream.get("r_frame_rate") or video_stream.get("avg_frame_rate"))
    return {
        "video_duration_sec": video_dur,
        "audio_duration_sec": audio_dur,
        "video_start_time_sec": video_start,
        "audio_start_time_sec": audio_start,
        "width": width_raw,
        "height": height_raw,
        "fps": fps,
    }


def parse_blackdetect_log(stderr_text: str) -> list[BlackInterval]:
    """Parse FFmpeg blackdetect stderr log lines into BlackInterval models."""
    intervals: list[BlackInterval] = []
    for match in _BLACKDETECT_RE.finditer(stderr_text):
        intervals.append(
            BlackInterval(
                start_sec=float(match.group("start")),
                end_sec=float(match.group("end")),
                duration_sec=float(match.group("duration")),
            )
        )
    return intervals


def parse_loudnorm_log(stderr_text: str) -> tuple[float, float]:
    """Parse FFmpeg loudnorm JSON output block and return `(integrated_lufs, true_peak_dbtp)`."""
    blocks = _JSON_BLOCK_RE.findall(stderr_text)
    for raw_block in reversed(blocks):
        try:
            parsed = json.loads(raw_block)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and "input_i" in parsed and "input_tp" in parsed:
            lufs = _parse_float_field(parsed["input_i"], "input_i")
            tp = _parse_float_field(parsed["input_tp"], "input_tp")
            return lufs, tp

    raise OperatingError(
        code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
        stage=PipelineStage.QC_CHECK,
        message="Unable to locate valid loudnorm JSON metrics in FFmpeg log",
        retryable=True,
    )


def parse_probe_outputs(
    ffprobe_json: str,
    blackdetect_stderr: str,
    loudnorm_stderr: str,
) -> MediaProbeStats:
    """Combine ffprobe JSON, blackdetect stderr, and loudnorm stderr into MediaProbeStats."""
    ff_metrics = parse_ffprobe_json(ffprobe_json)
    black_intervals = parse_blackdetect_log(blackdetect_stderr)
    integrated_lufs, true_peak_dbtp = parse_loudnorm_log(loudnorm_stderr)

    return MediaProbeStats(
        video_duration_sec=float(ff_metrics["video_duration_sec"]),
        audio_duration_sec=float(ff_metrics["audio_duration_sec"]),
        video_start_time_sec=float(ff_metrics["video_start_time_sec"]),
        audio_start_time_sec=float(ff_metrics["audio_start_time_sec"]),
        width=int(ff_metrics["width"]),
        height=int(ff_metrics["height"]),
        fps=float(ff_metrics["fps"]),
        black_intervals=black_intervals,
        integrated_lufs=integrated_lufs,
        true_peak_dbtp=true_peak_dbtp,
    )
