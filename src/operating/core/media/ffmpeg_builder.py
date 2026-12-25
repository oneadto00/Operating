"""Deterministic FFmpeg command argument array builders (zero shell execution)."""

from __future__ import annotations

from typing import Any, Literal, NoReturn

from pydantic import BaseModel, ConfigDict, model_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage

_ALLOWED_PRESETS: frozenset[str] = frozenset({"medium", "fast", "slow"})


def _normalize_posix_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def escape_ffmpeg_filter_path(path: str) -> str:
    """Normalize to POSIX slashes and escape FFmpeg filtergraph special characters."""
    normalized = _normalize_posix_path(path)
    escaped = normalized.replace(":", r"\:")
    escaped = escaped.replace("'", r"\'")
    escaped = escaped.replace("[", r"\[")
    escaped = escaped.replace("]", r"\]")
    return escaped


def _raise_cmd_invalid(message: str, details: dict[str, Any] | None = None) -> NoReturn:
    raise OperatingError(
        code=ErrorCode.E4002_FFMPEG_CMD_INVALID,
        stage=PipelineStage.SUBTITLE_ASSEMBLY,
        message=message,
        retryable=False,
        details=details or {},
    )


class AssembleSpec(BaseModel):
    """Deterministic FFmpeg video/audio/subtitle assembly specification."""

    model_config = ConfigDict(extra="forbid")

    video_path: str
    voice_audio_path: str
    subtitle_ass_path: str
    output_path: str
    bgm_audio_path: str | None = None
    bgm_volume: float = 0.12
    loop_video: bool = False
    width: int = 1080
    height: int = 1920
    fps: int = 30
    video_crf: int = 20
    video_preset: Literal["medium", "fast", "slow"] = "medium"
    target_lufs: float = -16.0
    target_true_peak: float = -1.5
    target_lra: float = 11.0

    @model_validator(mode="before")
    @classmethod
    def _validate_assemble_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        for key in ("video_path", "voice_audio_path", "subtitle_ass_path", "output_path"):
            val = data.get(key)
            if not isinstance(val, str) or not val.strip():
                _raise_cmd_invalid(f"AssembleSpec requires non-empty '{key}'", {"field": key})

        width = data.get("width", 1080)
        height = data.get("height", 1920)
        fps = data.get("fps", 30)
        bgm_volume = data.get("bgm_volume", 0.12)
        loop_video = data.get("loop_video", False)
        video_crf = data.get("video_crf", 20)
        video_preset = data.get("video_preset", "medium")

        if not isinstance(loop_video, bool):
            _raise_cmd_invalid(
                f"AssembleSpec loop_video must be a boolean, got {loop_video!r}",
                {"loop_video": str(loop_video)},
            )

        if not isinstance(width, int) or isinstance(width, bool) or width <= 0:
            _raise_cmd_invalid(f"AssembleSpec width must be > 0, got {width!r}", {"width": width})
        if not isinstance(height, int) or isinstance(height, bool) or height <= 0:
            _raise_cmd_invalid(
                f"AssembleSpec height must be > 0, got {height!r}",
                {"height": height},
            )
        if not isinstance(fps, int) or isinstance(fps, bool) or fps <= 0:
            _raise_cmd_invalid(f"AssembleSpec fps must be > 0, got {fps!r}", {"fps": fps})
        if (
            not isinstance(bgm_volume, (int, float))
            or isinstance(bgm_volume, bool)
            or bgm_volume <= 0.0
            or bgm_volume > 1.0
        ):
            _raise_cmd_invalid(
                f"AssembleSpec bgm_volume must be in (0.0, 1.0], got {bgm_volume!r}",
                {"bgm_volume": bgm_volume},
            )
        if (
            not isinstance(video_crf, int)
            or isinstance(video_crf, bool)
            or not 0 <= video_crf <= 51
        ):
            _raise_cmd_invalid(
                f"AssembleSpec video_crf must be in [0, 51], got {video_crf!r}",
                {"video_crf": video_crf},
            )
        if video_preset not in _ALLOWED_PRESETS:
            _raise_cmd_invalid(
                f"AssembleSpec video_preset must be one of {sorted(_ALLOWED_PRESETS)}",
                {"video_preset": str(video_preset)},
            )

        cleaned = dict(data)
        for key in ("video_path", "voice_audio_path", "subtitle_ass_path", "output_path"):
            cleaned[key] = _normalize_posix_path(str(cleaned[key]))
        if cleaned.get("bgm_audio_path") is not None:
            bgm_raw = str(cleaned["bgm_audio_path"])
            cleaned["bgm_audio_path"] = _normalize_posix_path(bgm_raw) if bgm_raw.strip() else None
        return cleaned


class CoverSpec(BaseModel):
    """Deterministic FFmpeg cover frame extraction specification."""

    model_config = ConfigDict(extra="forbid")

    video_path: str
    output_image_path: str
    timestamp_sec: float = 1.0

    @model_validator(mode="before")
    @classmethod
    def _validate_cover_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        for key in ("video_path", "output_image_path"):
            val = data.get(key)
            if not isinstance(val, str) or not val.strip():
                _raise_cmd_invalid(f"CoverSpec requires non-empty '{key}'", {"field": key})

        ts = data.get("timestamp_sec", 1.0)
        if not isinstance(ts, (int, float)) or isinstance(ts, bool) or ts < 0.0:
            _raise_cmd_invalid(
                f"CoverSpec timestamp_sec must be >= 0.0, got {ts!r}",
                {"timestamp_sec": ts},
            )

        cleaned = dict(data)
        cleaned["video_path"] = _normalize_posix_path(str(cleaned["video_path"]))
        cleaned["output_image_path"] = _normalize_posix_path(str(cleaned["output_image_path"]))
        return cleaned


def build_assemble_command(spec: AssembleSpec) -> list[str]:
    """Build deterministic FFmpeg argv list for video+voice(+bgm)+ASS+loudnorm assembly."""
    escaped_ass = escape_ffmpeg_filter_path(spec.subtitle_ass_path)
    loudnorm = (
        f"loudnorm=I={spec.target_lufs:g}:TP={spec.target_true_peak:g}:LRA={spec.target_lra:g}"
    )

    video_chain = (
        f"[0:v]scale={spec.width}:{spec.height}:force_original_aspect_ratio=decrease,"
        f"pad={spec.width}:{spec.height}:(ow-iw)/2:(oh-ih)/2,"
        f"fps={spec.fps},ass='{escaped_ass}'[vout]"
    )

    cmd: list[str] = ["ffmpeg", "-y"]
    if spec.loop_video:
        cmd.extend(["-stream_loop", "-1"])
    cmd.extend(
        [
            "-i",
            spec.video_path,
            "-i",
            spec.voice_audio_path,
        ]
    )

    if spec.bgm_audio_path is not None:
        cmd.extend(["-i", spec.bgm_audio_path])
        audio_chain = (
            "[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[voice];"
            f"[2:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={spec.bgm_volume:g}[bgm];"
            f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2,{loudnorm}[aout]"
        )
    else:
        audio_chain = (
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"{loudnorm}[aout]"
        )

    filter_complex = f"{video_chain};{audio_chain}"
    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            spec.video_preset,
            "-crf",
            str(spec.video_crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            spec.output_path,
        ]
    )
    return cmd


def build_cover_command(spec: CoverSpec) -> list[str]:
    """Build deterministic FFmpeg argv list to extract a single PNG cover frame."""
    return [
        "ffmpeg",
        "-y",
        "-ss",
        f"{spec.timestamp_sec:.3f}",
        "-i",
        spec.video_path,
        "-frames:v",
        "1",
        "-q:v",
        "2",
        spec.output_image_path,
    ]
