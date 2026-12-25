"""Golden-file and boundary unit tests for ASS subtitle generation."""

from __future__ import annotations

from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.compliance import build_ai_disclosure
from operating.core.media.subtitle_ass import (
    ASSStyleConfig,
    SubtitleSegment,
    format_ass_timestamp,
    generate_ass,
    wrap_caption_text,
)
from operating.core.schemas import AIGeneratedDisclosure
from operating.core.schemas import SubtitleSegment as SchemaSubtitleSegment

GOLDEN_ASS_PATH = Path(__file__).resolve().parents[2] / "golden" / "sample_course_short.ass"


def test_subtitle_segment_is_reexported_from_core_schemas() -> None:
    assert SubtitleSegment is SchemaSubtitleSegment


def test_generate_ass_matches_golden_file_byte_for_byte() -> None:
    segments = [
        SubtitleSegment(
            index=1,
            start_sec=0.0,
            end_sec=3.25,
            text="模型是怎么一步步学会预测的？",
        ),
        SubtitleSegment(
            index=2,
            start_sec=3.25,
            end_sec=7.80,
            text="梯度下降沿着负梯度方向，不断迭代更新模型参数。",
        ),
        SubtitleSegment(
            index=3,
            start_sec=7.80,
            end_sec=12.50,
            text="常见初始学习率设为0.01，帮助模型稳定收敛。",
        ),
    ]
    actual = generate_ass(segments, ASSStyleConfig(), build_ai_disclosure())
    expected = GOLDEN_ASS_PATH.read_text(encoding="utf-8")

    assert actual == expected
    assert "Style: AIDisclosure" in actual
    assert "本视频由AI辅助生成，内容仅供学习参考" in actual


def test_wrap_caption_text_and_ass_escaping() -> None:
    wrapped = wrap_caption_text(
        "今天我们来学习深度学习中非常关键的反向传播算法原理",
        max_chars_per_line=10,
    )
    assert r"\N" in wrapped
    lines = wrapped.split(r"\N")
    assert all(len(line) <= 10 for line in lines)

    escaped = wrap_caption_text(r"公式{x+y}与路径a\b测试", max_chars_per_line=30)
    assert r"\{x+y\}" in escaped
    assert r"a\\b" in escaped


def test_format_ass_timestamp_precision() -> None:
    assert format_ass_timestamp(0.0) == "0:00:00.00"
    assert format_ass_timestamp(3.25) == "0:00:03.25"
    assert format_ass_timestamp(3661.05) == "1:01:01.05"


def test_generate_ass_rejects_invalid_segments_and_missing_disclosure() -> None:
    disclosure = build_ai_disclosure()

    with pytest.raises(OperatingError) as exc_empty:
        generate_ass([], ASSStyleConfig(), disclosure)
    assert exc_empty.value.code == ErrorCode.E4001_SUBTITLE_INVALID
    assert exc_empty.value.stage == PipelineStage.SUBTITLE_ASSEMBLY

    out_of_order = [
        SubtitleSegment(index=1, start_sec=5.0, end_sec=8.0, text="第二句"),
        SubtitleSegment(index=2, start_sec=2.0, end_sec=4.0, text="时间倒序"),
    ]
    with pytest.raises(OperatingError) as exc_order:
        generate_ass(out_of_order, ASSStyleConfig(), disclosure)
    assert exc_order.value.code == ErrorCode.E4001_SUBTITLE_INVALID

    valid_segments = [SubtitleSegment(index=1, start_sec=0.0, end_sec=2.0, text="合法字幕")]
    blank_disclosure = AIGeneratedDisclosure.model_construct(
        ai_generated=True,
        regulation_ref="《人工智能生成合成内容标识办法》",
        overlay_text="  ",
        caption_notice="声明",
        generator_id="operating-comfyui",
    )
    with pytest.raises(OperatingError) as exc_label:
        generate_ass(valid_segments, ASSStyleConfig(), blank_disclosure)
    assert exc_label.value.code == ErrorCode.E2005_AI_LABEL_MISSING
