"""Deterministic ASS v4+ subtitle generator with mandatory AI disclosure layer."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.compliance.ai_label import validate_ai_disclosure
from operating.core.schemas import AIGeneratedDisclosure, SubtitleSegment

_BREAK_PUNCTUATION: frozenset[str] = frozenset("，。、；：？！,; ")


class ASSStyleConfig(BaseModel):
    """Vertical 9:16 ASS subtitle layout and typography configuration."""

    model_config = ConfigDict(extra="forbid")

    play_res_x: int = Field(default=1080, gt=0)
    play_res_y: int = Field(default=1920, gt=0)
    font_name: str = Field(default="Noto Sans CJK SC", min_length=1)
    font_size: int = Field(default=58, gt=0)
    margin_v: int = Field(default=260, ge=0)
    max_chars_per_line: int = Field(default=14, ge=4)
    disclosure_font_size: int = Field(default=28, gt=0)


def format_ass_timestamp(seconds: float) -> str:
    """Format non-negative seconds as deterministic ASS `H:MM:SS.cc` timestamp."""
    if seconds < 0.0:
        raise OperatingError(
            code=ErrorCode.E4001_SUBTITLE_INVALID,
            stage=PipelineStage.SUBTITLE_ASSEMBLY,
            message=f"ASS timestamp cannot be negative: {seconds}",
            retryable=False,
            details={"seconds": seconds},
        )
    total_cs = round(seconds * 100)
    hours = total_cs // 360000
    rem = total_cs % 360000
    minutes = rem // 6000
    rem %= 6000
    secs = rem // 100
    cs = rem % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_line(line: str) -> str:
    escaped = line.replace("\\", r"\\")
    escaped = escaped.replace("{", r"\{").replace("}", r"\}")
    return escaped


def wrap_caption_text(text: str, max_chars_per_line: int = 14) -> str:
    """Wrap caption text cleanly by punctuation/width and escape ASS control chars."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise OperatingError(
            code=ErrorCode.E4001_SUBTITLE_INVALID,
            stage=PipelineStage.SUBTITLE_ASSEMBLY,
            message="Subtitle caption text cannot be empty",
            retryable=False,
        )

    wrapped_lines: list[str] = []
    min_break = max(1, max_chars_per_line // 2)

    for paragraph in normalized.split("\n"):
        remaining = paragraph.strip()
        while remaining:
            if len(remaining) <= max_chars_per_line:
                wrapped_lines.append(_escape_ass_line(remaining))
                break

            window = remaining[:max_chars_per_line]
            split_idx = -1
            for idx in range(len(window) - 1, min_break - 1, -1):
                if window[idx] in _BREAK_PUNCTUATION:
                    split_idx = idx + 1
                    break
            if split_idx == -1:
                split_idx = max_chars_per_line

            chunk = remaining[:split_idx].rstrip(" ")
            wrapped_lines.append(_escape_ass_line(chunk))
            remaining = remaining[split_idx:].lstrip(" ")

    return r"\N".join(wrapped_lines)


def generate_ass(
    segments: Sequence[SubtitleSegment],
    style: ASSStyleConfig,
    disclosure: AIGeneratedDisclosure | None,
) -> str:
    """Render deterministic ASS v4+ text with MainCaption and AIDisclosure layers."""
    valid_disclosure = validate_ai_disclosure(disclosure)
    if not segments:
        raise OperatingError(
            code=ErrorCode.E4001_SUBTITLE_INVALID,
            stage=PipelineStage.SUBTITLE_ASSEMBLY,
            message="At least one SubtitleSegment is required to generate ASS subtitles",
            retryable=False,
        )

    prev_start = -1.0
    max_end = 0.0
    dialogue_lines: list[str] = []

    for seg in segments:
        if seg.start_sec < prev_start:
            raise OperatingError(
                code=ErrorCode.E4001_SUBTITLE_INVALID,
                stage=PipelineStage.SUBTITLE_ASSEMBLY,
                message=(
                    f"SubtitleSegment index={seg.index} start_sec ({seg.start_sec}) precedes "
                    f"previous segment start_sec ({prev_start})"
                ),
                retryable=False,
                details={"index": seg.index, "start_sec": seg.start_sec, "prev_start": prev_start},
            )
        prev_start = seg.start_sec
        if seg.end_sec > max_end:
            max_end = seg.end_sec

        start_ts = format_ass_timestamp(seg.start_sec)
        end_ts = format_ass_timestamp(seg.end_sec)
        body = wrap_caption_text(seg.text, max_chars_per_line=style.max_chars_per_line)
        dialogue_lines.append(f"Dialogue: 0,{start_ts},{end_ts},MainCaption,,0,0,0,,{body}")

    disclosure_text = _escape_ass_line(valid_disclosure.overlay_text.strip())
    end_all_ts = format_ass_timestamp(max_end)
    dialogue_lines.append(
        f"Dialogue: 1,0:00:00.00,{end_all_ts},AIDisclosure,,0,0,0,,{disclosure_text}"
    )

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {style.play_res_x}",
        f"PlayResY: {style.play_res_y}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
        ),
        (
            f"Style: MainCaption,{style.font_name},{style.font_size},"
            f"&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,"
            f"60,60,{style.margin_v},1"
        ),
        (
            f"Style: AIDisclosure,{style.font_name},{style.disclosure_font_size},"
            "&H40FFFFFF,&H0000FFFF,&H40000000,&H80000000,0,0,0,0,100,100,0,0,1,2,0,9,36,36,48,1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *dialogue_lines,
    ]
    return "\n".join(lines) + "\n"


__all__ = [
    "ASSStyleConfig",
    "SubtitleSegment",
    "format_ass_timestamp",
    "generate_ass",
    "wrap_caption_text",
]
