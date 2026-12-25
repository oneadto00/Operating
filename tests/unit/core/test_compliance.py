"""Unit tests for content compliance, fact verification, and AI disclosure."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.compliance import (
    CourseFactChecker,
    ForbiddenWordChecker,
    build_ai_disclosure,
    check_script_compliance,
    enforce_compliance_report,
    run_compliance_check,
    validate_ai_disclosure,
)
from operating.core.schemas import (
    AIGeneratedDisclosure,
    ApprovedTopic,
    CourseFactRef,
    CourseScript,
    FactClaim,
    SceneShot,
)

RULESET_PATH = Path(__file__).resolve().parents[3] / "prompts" / "compliance" / "v1.0.0.json"


def _approved_topic() -> ApprovedTopic:
    return ApprovedTopic(
        topic_id="topic-gd-01",
        title="梯度下降的核心直觉",
        target_audience="AI入门学员",
        target_duration_sec=45,
        visual_style="极简科技风",
        approval_status="approved",
        approved_by="editor_01",
        approved_at=datetime(2026, 12, 25, 8, 0, tzinfo=UTC),
        course_facts=[
            CourseFactRef(
                fact_id="FACT-001",
                source_doc="chapter2.md#L15",
                statement="梯度下降沿着损失函数的负梯度方向迭代更新参数，常见初始学习率为 0.01。",
                keywords=["梯度下降", "负梯度", "0.01"],
            )
        ],
    )


def _make_script(
    *,
    title: str = "用生活直觉理解梯度下降",
    narration: str = "第一步我们来看线性回归，沿着负梯度方向更新参数，常见初始学习率为 0.01。",
    fact_claims: list[FactClaim] | None = None,
) -> CourseScript:
    return CourseScript(
        topic_id="topic-gd-01",
        title=title,
        hook="今天用爬山类比讲清楚梯度下降。",
        scenes=[
            SceneShot(
                scene_index=1,
                narration=narration,
                visual_prompt="Mountain descent path illustration",
                estimated_duration_sec=20.0,
                media_type="image",
            )
        ],
        fact_claims=(
            fact_claims
            if fact_claims is not None
            else [
                FactClaim(
                    fact_id="FACT-001",
                    claim_text="梯度下降沿负梯度方向迭代更新参数，初始学习率常设为 0.01。",
                )
            ]
        ),
        caption_summary="梯度下降核心原理速览。",
    )


def test_forbidden_word_checker_blocks_superlatives_and_promises_without_false_positives() -> None:
    checker = ForbiddenWordChecker(RULESET_PATH)

    hits = checker.scan_text("全网第一AI课程，100%包过，国家级名师授课", field_path="title")
    matched = {(h.matched_term, h.rule_category) for h in hits}
    assert ("全网第一", "ad_law_superlative") in matched
    assert ("100%包过", "platform_forbidden") in matched
    assert ("国家级", "ad_law_superlative") in matched
    assert all(h.severity == "block" and h.field_path == "title" for h in hits)

    # Regression: normal educational phrases must NOT trigger false positives.
    clean_hits = checker.scan_text(
        "第一步我们来看线性回归，第一种方法使用绝对值误差并求唯一解。",
        field_path="scenes[0].narration",
    )
    assert clean_hits == []


def test_check_script_compliance_reports_exact_violations_without_mutating_script() -> None:
    topic = _approved_topic()
    bad_title = "全网第一AI课程，100%包过"
    script = _make_script(title=bad_title)

    report = check_script_compliance(topic=topic, script=script, ruleset_path=RULESET_PATH)
    assert report.passed is False
    assert script.title == bad_title  # Must never silently mutate/strip script text

    matched = {(v.matched_term, v.rule_category) for v in report.violations}
    assert ("全网第一", "ad_law_superlative") in matched
    assert ("100%包过", "platform_forbidden") in matched

    with pytest.raises(OperatingError) as exc_info:
        enforce_compliance_report(report)
    assert exc_info.value.code == ErrorCode.E2003_FORBIDDEN_WORD
    assert exc_info.value.stage == PipelineStage.COMPLIANCE_CHECK


def test_course_fact_checker_catches_unknown_id_and_numeric_contradiction() -> None:
    topic = _approved_topic()
    fact_checker = CourseFactChecker()

    valid_script = _make_script()
    assert fact_checker.check(topic, valid_script) == []

    unknown_fact_script = _make_script(
        fact_claims=[FactClaim(fact_id="FACT-999", claim_text="未登记的课程结论")]
    )
    unknown_hits = fact_checker.check(topic, unknown_fact_script)
    assert len(unknown_hits) == 1
    assert unknown_hits[0].rule_category == "fact_mismatch"
    assert unknown_hits[0].severity == "block"

    mismatch_numeric_script = _make_script(
        fact_claims=[
            FactClaim(
                fact_id="FACT-001",
                claim_text="梯度下降沿负梯度方向更新参数，初始学习率固定为 9.99。",
            )
        ]
    )
    mismatch_hits = fact_checker.check(topic, mismatch_numeric_script)
    assert len(mismatch_hits) == 1
    assert mismatch_hits[0].rule_category == "fact_mismatch"

    report = run_compliance_check(
        topic=topic,
        script=unknown_fact_script,
        disclosure=build_ai_disclosure(),
        ruleset_path=RULESET_PATH,
    )
    assert report.passed is False
    with pytest.raises(OperatingError) as exc_fact:
        enforce_compliance_report(report)
    assert exc_fact.value.code == ErrorCode.E2004_FACT_MISMATCH


def test_ai_disclosure_generation_and_missing_label_rejection() -> None:
    disclosure = build_ai_disclosure()
    assert disclosure.ai_generated is True
    assert disclosure.regulation_ref == "《人工智能生成合成内容标识办法》"
    assert "AI" in disclosure.overlay_text
    assert "AI" in disclosure.caption_notice
    assert disclosure.generator_id == "operating-comfyui"

    validate_ai_disclosure(disclosure)

    with pytest.raises(OperatingError) as exc_none:
        validate_ai_disclosure(None)
    assert exc_none.value.code == ErrorCode.E2005_AI_LABEL_MISSING
    assert exc_none.value.stage == PipelineStage.COMPLIANCE_CHECK

    empty_overlay = AIGeneratedDisclosure.model_construct(
        ai_generated=True,
        regulation_ref="《人工智能生成合成内容标识办法》",
        overlay_text="   ",
        caption_notice="ok",
        generator_id="operating-comfyui",
    )
    with pytest.raises(OperatingError) as exc_blank:
        validate_ai_disclosure(empty_overlay)
    assert exc_blank.value.code == ErrorCode.E2005_AI_LABEL_MISSING


def test_full_compliance_check_passes_clean_script() -> None:
    topic = _approved_topic()
    script = _make_script()
    disclosure = build_ai_disclosure()

    report = run_compliance_check(
        topic=topic,
        script=script,
        disclosure=disclosure,
        ruleset_path=RULESET_PATH,
    )
    assert report.passed is True
    assert report.ruleset_version == "1.0.0"
    assert report.violations == []
    assert report.disclosure == disclosure
    enforce_compliance_report(report)
