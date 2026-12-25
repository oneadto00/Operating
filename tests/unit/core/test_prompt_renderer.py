"""Unit tests for versioned Jinja2 prompt rendering engine."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.prompts.renderer import PromptRenderer, RenderedPrompt

PROMPTS_ROOT = Path(__file__).resolve().parents[3] / "prompts"


def test_prompt_renderer_is_deterministic_and_computes_sha256() -> None:
    renderer = PromptRenderer(PROMPTS_ROOT)
    context = {
        "topic_title": "什么是梯度下降",
        "target_audience": "AI初学者",
        "duration_seconds": 45,
        "course_facts": ["梯度下降沿负梯度方向更新参数"],
    }

    first = renderer.render("course_script", "1.0.0", context)
    second = renderer.render("course_script", "1.0.0", context)

    assert isinstance(first, RenderedPrompt)
    assert first.template_name == "course_script"
    assert first.template_version == "1.0.0"
    assert first.content == second.content
    assert first.sha256 == second.sha256
    assert re.fullmatch(r"[a-f0-9]{64}", first.sha256)
    assert "什么是梯度下降" in first.content
    assert "梯度下降沿负梯度方向更新参数" in first.content

    visual = renderer.render(
        "visual_prompt",
        "1.0.0",
        {
            "scene_description": "三维损失函数山谷与下降箭头",
            "visual_style": "极简科技蓝",
            "aspect_ratio": "9:16",
        },
    )
    assert "9:16" in visual.content
    assert re.fullmatch(r"[a-f0-9]{64}", visual.sha256)


def test_prompt_renderer_rejects_missing_variables_strictly() -> None:
    renderer = PromptRenderer(PROMPTS_ROOT)
    with pytest.raises(OperatingError) as exc_info:
        renderer.render(
            "course_script",
            "1.0.0",
            {
                "target_audience": "AI初学者",
                "duration_seconds": 45,
                "course_facts": ["fact"],
            },
        )

    assert exc_info.value.code == ErrorCode.E2002_SCHEMA_INVALID
    assert exc_info.value.stage == PipelineStage.SCRIPT_GEN
    assert "topic_title" in exc_info.value.message


def test_prompt_renderer_rejects_missing_version_and_path_traversal() -> None:
    renderer = PromptRenderer(PROMPTS_ROOT)

    with pytest.raises(OperatingError) as exc_missing:
        renderer.render("course_script", "9.9.9", {})
    assert exc_missing.value.code == ErrorCode.E2002_SCHEMA_INVALID

    for bad_name, bad_ver in [
        ("../compliance", "1.0.0"),
        ("course_script", "../../etc/passwd"),
        ("course_script/sub", "1.0.0"),
        ("course_script", "latest"),
    ]:
        with pytest.raises(OperatingError) as exc_bad:
            renderer.render(bad_name, bad_ver, {})
        assert exc_bad.value.code == ErrorCode.E2002_SCHEMA_INVALID
