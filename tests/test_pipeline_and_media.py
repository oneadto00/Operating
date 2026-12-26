"""End-to-end offline media & workflow tests producing a real playable MP4 via FFmpeg."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from operating.media import build_ass_text, build_srt_text
from operating.pipeline import WorkflowPipeline
from operating.schemas import RuntimeAPIConfig, SubtitleCue, TopicInput
from operating.tts import build_cues_for_scene, split_narration_to_phrases


def test_subtitle_splitting_and_ass_srt_export() -> None:
    phrases = split_narration_to_phrases(
        "别再一条条手动剪视频了！今天带你用清晰工作流搞定自动化课程短视频。",
        max_chars=14,
    )
    assert len(phrases) >= 2
    cues = build_cues_for_scene(
        "第一步输入选题，第二步一键生成脚本与成片。",
        start_offset_sec=0.0,
        spoken_duration_sec=4.0,
        start_index=1,
    )
    assert isinstance(cues[0], SubtitleCue)
    assert cues[-1].end_sec == 4.0

    ass = build_ass_text(cues, "本视频由AI辅助生成")
    assert "[V4+ Styles]" in ass
    assert "Style: MainCaption" in ass
    assert "Style: AIDisclosure" in ass

    srt = build_srt_text(cues)
    assert "00:00:00,000 -->" in srt


def test_offline_workflow_produces_real_playable_mp4(tmp_path: Path) -> None:
    pipeline = WorkflowPipeline(output_root=tmp_path)
    topic = TopicInput(
        title="用Python搭建AI课程短视频流水线",
        audience="AI运营与开发者",
        visual_style="现代深蓝科技渐变，极简卡片风",
        duration_seconds=12,
        scene_count=2,
        selling_points=["参数化提示词模板", "自动字幕与质检"],
    )
    cfg = RuntimeAPIConfig(
        provider="ark",
        api_key="should-never-appear-in-meta-123456",
        offline_demo=True,
        tts_engine="offline",
    )

    events: list[dict[str, object]] = []
    result = pipeline.run_full(topic, cfg, on_progress=events.append)

    run_dir = tmp_path / result.run_id
    video_path = run_dir / "video.mp4"
    cover_path = run_dir / "cover.png"
    meta_path = run_dir / "meta.json"
    ass_path = run_dir / "subtitles.ass"
    srt_path = run_dir / "subtitles.srt"

    assert video_path.is_file()
    assert video_path.stat().st_size > 10_000  # Real H.264 MP4, not mock bytes
    assert cover_path.is_file()
    assert cover_path.stat().st_size > 5_000
    assert ass_path.is_file()
    assert srt_path.is_file()
    assert len(result.scene_images) == 2

    # 4-dimension real ffprobe QC must pass
    assert result.qc.passed is True
    assert result.duration_sec >= 5.0
    assert any(ev.get("stage") == "done" for ev in events)

    # Zero secret leakage in meta.json
    meta_text = meta_path.read_text(encoding="utf-8")
    assert "should-never-appear-in-meta-123456" not in meta_text
    meta_obj = json.loads(meta_text)
    assert "api_key" not in meta_obj["config_summary"]
    assert not (run_dir / "_work").exists()


def test_list_history_ignores_legacy_extra_fields(tmp_path: Path) -> None:
    pipeline = WorkflowPipeline(output_root=tmp_path)
    topic = TopicInput(title="兼容历史元数据字段测试", duration_seconds=10, scene_count=2)
    cfg = RuntimeAPIConfig(provider="ark", offline_demo=True, tts_engine="offline")
    result = pipeline.run_full(topic, cfg)

    meta_path = tmp_path / result.run_id / "meta.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["status"] = "completed"
    payload["error"] = None
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    history = pipeline.list_history()
    assert len(history) == 1
    assert history[0].run_id == result.run_id


def test_work_dir_cleaned_up_on_pipeline_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = WorkflowPipeline(output_root=tmp_path)
    topic = TopicInput(title="异常清理临时目录测试", duration_seconds=10, scene_count=2)
    cfg = RuntimeAPIConfig(provider="ark", offline_demo=True, tts_engine="offline")
    script, _ = pipeline.generate_script(topic, cfg)

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated assemble failure")

    monkeypatch.setattr("operating.pipeline.assemble_final_video", boom)

    try:
        pipeline.produce_video(topic, script, cfg)
    except RuntimeError as exc:
        assert "simulated assemble failure" in str(exc)
    else:
        raise AssertionError("Expected simulated failure")

    work_dirs = list(tmp_path.glob("*/_work"))
    assert work_dirs == []
