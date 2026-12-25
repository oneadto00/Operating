"""Unit tests for core Pydantic v2 domain schemas."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas import (
    AIGeneratedDisclosure,
    ApprovedTopic,
    CourseFactRef,
    CourseScript,
    FactClaim,
    PublishPackageManifest,
    QCCheckItem,
    QCReport,
    RejectionReasonTag,
    RejectionRecord,
    SceneShot,
    StepExecutionMetric,
    SubtitleSegment,
    validate_approved_topic,
)


def _sample_fact() -> CourseFactRef:
    return CourseFactRef(
        fact_id="FACT-001",
        source_doc="lesson01.md#L10",
        statement="梯度下降沿损失函数负梯度方向更新模型参数。",
        keywords=["梯度下降", "负梯度", "参数"],
    )


def _sample_topic_data() -> dict[str, object]:
    return {
        "topic_id": "topic-001",
        "title": "什么是梯度下降",
        "target_audience": "AI初学者",
        "target_duration_sec": 45,
        "visual_style": "科技蓝扁平教学风",
        "approval_status": "approved",
        "approved_by": "editor_01",
        "approved_at": datetime(2026, 12, 25, 8, 0, tzinfo=UTC),
        "course_facts": [_sample_fact()],
    }


def test_approved_topic_valid_and_unapproved_rejected() -> None:
    topic = validate_approved_topic(_sample_topic_data())
    assert topic.topic_id == "topic-001"
    assert topic.approval_status == "approved"
    assert len(topic.course_facts) == 1

    draft_data = _sample_topic_data()
    draft_data["approval_status"] = "draft"
    with pytest.raises(OperatingError) as exc_draft:
        validate_approved_topic(draft_data)
    assert exc_draft.value.code == ErrorCode.E2001_TOPIC_UNAPPROVED
    assert exc_draft.value.stage == PipelineStage.TOPIC_LOAD

    missing_approver = _sample_topic_data()
    missing_approver["approved_by"] = "   "
    with pytest.raises(OperatingError) as exc_approver:
        ApprovedTopic.model_validate(missing_approver)
    assert exc_approver.value.code == ErrorCode.E2001_TOPIC_UNAPPROVED

    extra_data = _sample_topic_data()
    extra_data["unexpected_field"] = "nope"
    with pytest.raises(ValidationError):
        ApprovedTopic.model_validate(extra_data)


@pytest.mark.parametrize(
    "bad_model_id",
    [
        "latest",
        "doubao-pro-latest",
        "seedream:latest",
        "ark/model/latest",
        "default",
        "auto",
        "   ",
    ],
)
def test_step_execution_metric_rejects_unpinned_model_ids(bad_model_id: str) -> None:
    with pytest.raises(OperatingError) as exc_info:
        StepExecutionMetric(
            stage=PipelineStage.SCRIPT_GEN,
            model_id=bad_model_id,
            seed=42,
            params={"temperature": 0.2},
            duration_ms=1200,
            retries=0,
            cost_cny=0.05,
            status="ok",
            error_code=None,
        )
    assert exc_info.value.code == ErrorCode.E1003_MODEL_UNPINNED


def test_step_execution_metric_accepts_pinned_model() -> None:
    metric = StepExecutionMetric(
        stage=PipelineStage.SCRIPT_GEN,
        model_id="doubao-1-5-pro-32k-250115",
        seed=42,
        params={"temperature": 0.2},
        duration_ms=850,
        retries=1,
        cost_cny=0.04,
        status="ok",
        error_code=None,
    )
    assert metric.model_id == "doubao-1-5-pro-32k-250115"
    assert metric.seed == 42


def test_course_script_and_scene_shots_validation() -> None:
    script = CourseScript(
        topic_id="topic-001",
        title="三分钟看懂梯度下降",
        hook="模型是怎么一步步学会预测的？",
        scenes=[
            SceneShot(
                scene_index=1,
                narration="第一步我们先看损失函数曲线。",
                visual_prompt="3D loss surface visualization",
                estimated_duration_sec=15.0,
                media_type="image",
            ),
            SceneShot(
                scene_index=2,
                narration="梯度下降沿负梯度方向更新参数。",
                visual_prompt="Arrow sliding down loss curve",
                estimated_duration_sec=20.0,
                media_type="video",
            ),
        ],
        fact_claims=[FactClaim(fact_id="FACT-001", claim_text="梯度下降沿负梯度方向更新参数。")],
        caption_summary="带你用直观曲线理解梯度下降核心原理。",
    )
    assert len(script.scenes) == 2

    with pytest.raises(OperatingError) as exc_gap:
        CourseScript(
            topic_id="topic-001",
            title="跳号测试",
            hook="hook",
            scenes=[
                SceneShot(
                    scene_index=1,
                    narration="第一镜",
                    visual_prompt="prompt 1",
                    estimated_duration_sec=5.0,
                    media_type="image",
                ),
                SceneShot(
                    scene_index=3,
                    narration="第三镜跳号",
                    visual_prompt="prompt 3",
                    estimated_duration_sec=5.0,
                    media_type="image",
                ),
            ],
            fact_claims=[],
            caption_summary="summary",
        )
    assert exc_gap.value.code == ErrorCode.E2002_SCHEMA_INVALID


def test_subtitle_segment_valid_and_invalid_cases() -> None:
    seg = SubtitleSegment(index=1, start_sec=0.0, end_sec=2.5, text="  梯度下降入门  ")
    assert seg.text == "梯度下降入门"

    for kwargs in [
        {"index": 0, "start_sec": 0.0, "end_sec": 1.0, "text": "ok"},
        {"index": 1, "start_sec": -0.5, "end_sec": 1.0, "text": "ok"},
        {"index": 1, "start_sec": 2.0, "end_sec": 2.0, "text": "ok"},
        {"index": 1, "start_sec": 3.0, "end_sec": 2.0, "text": "ok"},
        {"index": 1, "start_sec": 0.0, "end_sec": 1.0, "text": "   "},
    ]:
        with pytest.raises(OperatingError) as exc_info:
            SubtitleSegment(**kwargs)  # type: ignore[arg-type]
        assert exc_info.value.code == ErrorCode.E4001_SUBTITLE_INVALID
        assert exc_info.value.stage == PipelineStage.SUBTITLE_ASSEMBLY


def test_qc_publish_and_rejection_models() -> None:
    qc_item = QCCheckItem(
        dimension="duration",
        passed=True,
        measured_value=45.2,
        threshold_desc="15.0 <= duration <= 90.0",
        error_code=None,
    )
    qc_report = QCReport(passed=True, checks=[qc_item])
    assert qc_report.passed is True

    disclosure = AIGeneratedDisclosure(
        overlay_text="本视频由AI辅助生成，内容仅供学习参考",
        caption_notice="声明：本视频内容由AI辅助生成（依据《人工智能生成合成内容标识办法》）。",
    )
    manifest = PublishPackageManifest(
        task_id="task-001",
        topic_id="topic-001",
        video_file="final.mp4",
        cover_file="cover.png",
        subtitle_file="subtitles.ass",
        copy_file="copy.txt",
        meta_file="meta.json",
        disclosure=disclosure,
    )
    assert manifest.disclosure.ai_generated is True

    rejection = RejectionRecord(
        task_id="task-001",
        reviewer_id="reviewer_01",
        reviewed_at=datetime(2026, 12, 25, 9, 0, tzinfo=UTC),
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="字幕略微提前 0.2s",
    )
    assert rejection.tags == [RejectionReasonTag.SUBTITLE_SYNC]

    with pytest.raises(OperatingError) as exc_empty_tags:
        RejectionRecord(
            task_id="task-001",
            reviewer_id="reviewer_01",
            reviewed_at=datetime(2026, 12, 25, 9, 0, tzinfo=UTC),
            tags=[],
            comment="未选标签",
        )
    assert exc_empty_tags.value.code == ErrorCode.E8004_REJECTION_TAG_REQUIRED
