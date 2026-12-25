"""Offline unit tests for all 11 CS* nodes, IS_CHANGED determinism, and error propagation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from tests.fixtures.mock_clients import (
    TINY_MP4_BYTES,
    TINY_PNG_BYTES,
    build_dummy_settings,
    build_sample_approved_topic_dict,
    build_sample_course_script_dict,
    create_ark_mock_transport,
    create_doubao_tts_mock_transport,
    create_volc_visual_mock_transport,
)

from operating.clients import ArkClient, DoubaoTTSClient, VolcVisualClient
from operating.clients.base import RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.nodes import (
    CSArkScriptGen,
    CSArkSeedance,
    CSArkSeedream,
    CSBuildPublishPackage,
    CSComplianceGate,
    CSDoubaoTTS,
    CSFFmpegAssemble,
    CSLoadApprovedTopic,
    CSQualityCheck,
    CSSubtitleGenerate,
    CSVolcVisualProcess,
)
from operating.nodes.base import CommandResult, MetaContext, RuntimeRegistry

GOOD_FFPROBE_JSON = json.dumps(
    {
        "streams": [
            {
                "codec_type": "video",
                "width": 1080,
                "height": 1920,
                "r_frame_rate": "30/1",
                "duration": "45.000",
                "start_time": "0.000",
            },
            {
                "codec_type": "audio",
                "duration": "45.020",
                "start_time": "0.000",
            },
        ],
        "format": {"duration": "45.020"},
    }
)

BAD_DURATION_FFPROBE_JSON = json.dumps(
    {
        "streams": [
            {
                "codec_type": "video",
                "width": 1080,
                "height": 1920,
                "r_frame_rate": "30/1",
                "duration": "8.000",
                "start_time": "0.000",
            },
            {
                "codec_type": "audio",
                "duration": "8.000",
                "start_time": "0.000",
            },
        ],
        "format": {"duration": "8.000"},
    }
)

GOOD_LOUDNORM_STDERR = """
[Parsed_loudnorm_0 @ 0x1]
{
    "input_i" : "-16.0",
    "input_tp" : "-1.8",
    "input_lra" : "6.2",
    "input_thresh" : "-26.5"
}
"""


class FakeSubprocessRunner:
    """Offline command runner simulating ffmpeg assembly/cover and ffprobe/qc commands."""

    def __init__(
        self,
        *,
        fail_assemble: bool = False,
        ffprobe_json: str = GOOD_FFPROBE_JSON,
        blackdetect_stderr: str = "",
        loudnorm_stderr: str = GOOD_LOUDNORM_STDERR,
    ) -> None:
        self.fail_assemble = fail_assemble
        self.ffprobe_json = ffprobe_json
        self.blackdetect_stderr = blackdetect_stderr
        self.loudnorm_stderr = loudnorm_stderr
        self.commands: list[list[str]] = []

    def run(self, command: list[str], *, stage: PipelineStage) -> CommandResult:
        self.commands.append(list(command))
        binary = command[0]
        if binary == "ffprobe":
            return CommandResult(returncode=0, stdout=self.ffprobe_json, stderr="")

        if binary == "ffmpeg":
            joined = " ".join(command)
            if "blackdetect" in joined:
                return CommandResult(returncode=0, stdout="", stderr=self.blackdetect_stderr)
            if "print_format=json" in joined:
                return CommandResult(returncode=0, stdout="", stderr=self.loudnorm_stderr)
            if self.fail_assemble:
                return CommandResult(
                    returncode=1,
                    stdout="",
                    stderr="ffmpeg mock failure: invalid codec parameter",
                )
            output_path = Path(command[-1])
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if output_path.suffix == ".png":
                output_path.write_bytes(TINY_PNG_BYTES)
            else:
                output_path.write_bytes(TINY_MP4_BYTES)
            return CommandResult(returncode=0, stdout="", stderr="ok")

        return CommandResult(returncode=1, stdout="", stderr=f"unexpected command: {binary}")


def _build_offline_clients(
    *,
    ark_transport: httpx.BaseTransport | None = None,
) -> tuple[ArkClient, DoubaoTTSClient, VolcVisualClient]:
    settings = build_dummy_settings()
    policy = RetryPolicy(max_retries=0, base_delay_sec=0.0)
    ark = ArkClient(
        settings,
        transport=ark_transport or create_ark_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    tts = DoubaoTTSClient(
        settings,
        transport=create_doubao_tts_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    visual = VolcVisualClient(
        settings,
        transport=create_volc_visual_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    return ark, tts, visual


def test_is_changed_is_deterministic_for_all_external_generation_nodes() -> None:
    topic_json = json.dumps(build_sample_approved_topic_dict(), ensure_ascii=False)
    script_json = json.dumps(build_sample_course_script_dict(), ensure_ascii=False)
    meta_ctx = "{}"

    # 1. CSArkScriptGen
    h1 = CSArkScriptGen.IS_CHANGED(topic_json, meta_ctx, "doubao-pro-32k-241215", "1.0.0", 42, 0.2)
    h2 = CSArkScriptGen.IS_CHANGED(topic_json, meta_ctx, "doubao-pro-32k-241215", "1.0.0", 42, 0.2)
    h3 = CSArkScriptGen.IS_CHANGED(topic_json, meta_ctx, "doubao-pro-32k-241215", "1.0.0", 43, 0.2)
    h4 = CSArkScriptGen.IS_CHANGED(
        topic_json, meta_ctx, "doubao-1-5-pro-32k-250115", "1.0.0", 42, 0.2
    )
    assert h1 == h2 and h1 != h3 and h1 != h4

    # 2. CSDoubaoTTS
    t1 = CSDoubaoTTS.IS_CHANGED(
        script_json, meta_ctx, "doubao-tts-v1-202501", "zh_female_teaching_v1", 42, 1.0
    )
    t2 = CSDoubaoTTS.IS_CHANGED(
        script_json, meta_ctx, "doubao-tts-v1-202501", "zh_female_teaching_v1", 42, 1.0
    )
    t3 = CSDoubaoTTS.IS_CHANGED(
        script_json, meta_ctx, "doubao-tts-v1-202501", "zh_female_teaching_v1", 43, 1.0
    )
    assert t1 == t2 and t1 != t3

    # 3. CSArkSeedream
    i1 = CSArkSeedream.IS_CHANGED(
        script_json, meta_ctx, "doubao-seedream-3-0-t2i-250415", 42, 1080, 1920
    )
    i2 = CSArkSeedream.IS_CHANGED(
        script_json, meta_ctx, "doubao-seedream-3-0-t2i-250415", 42, 1080, 1920
    )
    i3 = CSArkSeedream.IS_CHANGED(
        script_json, meta_ctx, "doubao-seedream-3-0-t2i-250415", 43, 1080, 1920
    )
    assert i1 == i2 and i1 != i3

    # 4. CSArkSeedance
    v1 = CSArkSeedance.IS_CHANGED(
        script_json, "ref.png", meta_ctx, "doubao-seedance-1-0-pro-250528", 42, 5
    )
    v2 = CSArkSeedance.IS_CHANGED(
        script_json, "ref.png", meta_ctx, "doubao-seedance-1-0-pro-250528", 42, 5
    )
    v3 = CSArkSeedance.IS_CHANGED(
        script_json, "ref.png", meta_ctx, "doubao-seedance-1-0-pro-250528", 99, 5
    )
    assert v1 == v2 and v1 != v3

    # 5. CSVolcVisualProcess
    p1 = CSVolcVisualProcess.IS_CHANGED(
        "img.png", meta_ctx, "volc-visual-enhance-v1-202501", "enhance", 42
    )
    p2 = CSVolcVisualProcess.IS_CHANGED(
        "img.png", meta_ctx, "volc-visual-enhance-v1-202501", "enhance", 42
    )
    p3 = CSVolcVisualProcess.IS_CHANGED(
        "img.png", meta_ctx, "volc-visual-enhance-v1-202501", "safety_check", 42
    )
    assert p1 == p2 and p1 != p3


def test_all_eleven_nodes_execute_offline_and_produce_valid_publish_package(
    tmp_path: Path,
) -> None:
    recorded_ark_requests: list[httpx.Request] = []
    ark, tts, visual = _build_offline_clients(
        ark_transport=create_ark_mock_transport(recorded_requests=recorded_ark_requests)
    )
    runner = FakeSubprocessRunner()
    topic_dict = build_sample_approved_topic_dict()
    topic_dict["visual_style"] = "极简科技蓝板书风"
    topic_json = json.dumps(topic_dict, ensure_ascii=False)

    with RuntimeRegistry.override(
        settings=build_dummy_settings(),
        ark_client=ark,
        doubao_tts_client=tts,
        volc_visual_client=visual,
        subprocess_runner=runner,
    ):
        topic_out, ctx = CSLoadApprovedTopic().execute(
            topic_json=topic_json,
            task_id="task-001",
            batch_id="batch-001",
            output_root=str(tmp_path),
        )
        script_out, ctx = CSArkScriptGen().execute(
            topic=topic_out,
            meta_ctx=ctx,
            model_id="doubao-pro-32k-241215",
            prompt_version="1.0.0",
            seed=42,
            temperature=0.2,
        )
        script_out, compliance_out, ctx = CSComplianceGate().execute(
            topic=topic_out,
            script=script_out,
            meta_ctx=ctx,
            ruleset_path="prompts/compliance/v1.0.0.json",
        )
        audio_path, segments_out, ctx = CSDoubaoTTS().execute(
            script=script_out,
            meta_ctx=ctx,
            model_id="doubao-tts-v1-202501",
            voice_id="zh_female_teaching_v1",
            seed=43,
            speed=1.0,
        )
        image_path, ctx = CSArkSeedream().execute(
            script=script_out,
            meta_ctx=ctx,
            model_id="doubao-seedream-3-0-t2i-250415",
            seed=44,
            width=1080,
            height=1920,
        )
        processed_img_path, ctx = CSVolcVisualProcess().execute(
            image_path=image_path,
            meta_ctx=ctx,
            model_id="volc-visual-enhance-v1-202501",
            operation="enhance",
            seed=45,
        )
        video_clip_path, ctx = CSArkSeedance().execute(
            script=script_out,
            reference_image_path=processed_img_path,
            meta_ctx=ctx,
            model_id="doubao-seedance-1-0-pro-250528",
            seed=46,
            duration_sec=5,
        )
        ass_path, ctx = CSSubtitleGenerate().execute(
            subtitle_segments=segments_out,
            compliance_report=compliance_out,
            meta_ctx=ctx,
        )
        video_path, cover_path, ctx = CSFFmpegAssemble().execute(
            video_clip_path=video_clip_path,
            audio_path=audio_path,
            ass_path=ass_path,
            meta_ctx=ctx,
            width=1080,
            height=1920,
            fps=30,
        )
        qc_out, ctx = CSQualityCheck().execute(
            video_path=video_path,
            meta_ctx=ctx,
            fail_on_qc_error=True,
        )
        publish_output = CSBuildPublishPackage().execute(
            topic=topic_out,
            script=script_out,
            compliance_report=compliance_out,
            qc_report=qc_out,
            video_path=video_path,
            cover_path=cover_path,
            ass_path=ass_path,
            meta_ctx=ctx,
        )

    assert isinstance(publish_output, dict)
    assert "ui" in publish_output and "result" in publish_output
    package_dir_str, meta_json_str = publish_output["result"]
    assert publish_output["ui"]["package_dir"] == [package_dir_str]
    assert publish_output["ui"]["meta_json_path"] == [meta_json_str]

    # Verify Seedream received topic.visual_style via MetaContext instead of hardcoded style.
    image_req = next(r for r in recorded_ark_requests if r.url.path.endswith("/images/generations"))
    image_body = json.loads(image_req.content.decode("utf-8"))
    assert "极简科技蓝板书风" in image_body["prompt"]

    # Verify CSFFmpegAssemble loops short Seedance clip to match full narration duration.
    assemble_cmd = runner.commands[0]
    assert assemble_cmd[0] == "ffmpeg"
    loop_idx = assemble_cmd.index("-stream_loop")
    assert assemble_cmd[loop_idx + 1] == "-1"
    assert assemble_cmd[loop_idx + 2] == "-i"

    parsed_ctx = MetaContext.model_validate_json(ctx)
    assert len(parsed_ctx.steps) == 10

    package_dir = Path(package_dir_str)
    meta_json_path = Path(meta_json_str)
    assert package_dir.is_dir()
    for required_file in ("video.mp4", "cover.png", "subtitles.ass", "copy.txt", "meta.json"):
        fpath = package_dir / required_file
        assert fpath.is_file() and fpath.stat().st_size > 0

    ass_content = (package_dir / "subtitles.ass").read_text(encoding="utf-8")
    assert "Style: AIDisclosure" in ass_content

    copy_content = (package_dir / "copy.txt").read_text(encoding="utf-8")
    assert "人工智能生成合成内容标识办法" in copy_content

    meta_data = json.loads(meta_json_path.read_text(encoding="utf-8"))
    assert meta_data["qc_result"]["passed"] is True
    assert meta_data["ai_disclosure"]["ai_generated"] is True
    assert len(meta_data["steps"]) == 11
    assert meta_data["total_cost_cny"] > 0.0


def test_nodes_raise_explicit_operating_errors_without_silent_fallbacks(tmp_path: Path) -> None:
    # 1. Unapproved topic -> E2001_TOPIC_UNAPPROVED
    unapproved = build_sample_approved_topic_dict()
    unapproved["approval_status"] = "draft"
    with pytest.raises(OperatingError) as exc_topic:
        CSLoadApprovedTopic().execute(
            topic_json=json.dumps(unapproved, ensure_ascii=False),
            task_id="task-fail-1",
            batch_id="batch-fail",
            output_root=str(tmp_path),
        )
    assert exc_topic.value.code == ErrorCode.E2001_TOPIC_UNAPPROVED
    assert exc_topic.value.stage == PipelineStage.TOPIC_LOAD

    # Load a valid topic for downstream error checks
    valid_topic_out, valid_ctx = CSLoadApprovedTopic().execute(
        topic_json=json.dumps(build_sample_approved_topic_dict(), ensure_ascii=False),
        task_id="task-fail-2",
        batch_id="batch-fail",
        output_root=str(tmp_path),
    )

    # 2. Forbidden advertising law superlative -> E2003_FORBIDDEN_WORD
    bad_script = build_sample_course_script_dict()
    bad_script["hook"] = "全网第一神课，100%包过！"
    with pytest.raises(OperatingError) as exc_comp:
        CSComplianceGate().execute(
            topic=valid_topic_out,
            script=json.dumps(bad_script, ensure_ascii=False),
            meta_ctx=valid_ctx,
            ruleset_path="prompts/compliance/v1.0.0.json",
        )
    assert exc_comp.value.code == ErrorCode.E2003_FORBIDDEN_WORD
    assert exc_comp.value.stage == PipelineStage.COMPLIANCE_CHECK

    # 3. Upstream HTTP 500 -> explicit OperatingError (E3xxx)
    ark_500, tts, visual = _build_offline_clients(
        ark_transport=httpx.MockTransport(lambda req: httpx.Response(500, text="internal error"))
    )
    with (
        RuntimeRegistry.override(
            settings=build_dummy_settings(),
            ark_client=ark_500,
            doubao_tts_client=tts,
            volc_visual_client=visual,
        ),
        pytest.raises(OperatingError) as exc_ark,
    ):
        CSArkScriptGen().execute(
            topic=valid_topic_out,
            meta_ctx=valid_ctx,
            model_id="doubao-pro-32k-241215",
            prompt_version="1.0.0",
            seed=42,
            temperature=0.2,
        )
    assert exc_ark.value.code in (
        ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED,
        ErrorCode.E3004_EXTERNAL_API_ERROR,
    )
    assert exc_ark.value.stage == PipelineStage.SCRIPT_GEN

    # 4. FFmpeg non-zero exit -> E4003_FFMPEG_EXEC_FAILED
    fail_runner = FakeSubprocessRunner(fail_assemble=True)
    with (
        RuntimeRegistry.override(subprocess_runner=fail_runner),
        pytest.raises(OperatingError) as exc_ffmpeg,
    ):
        CSFFmpegAssemble().execute(
            video_clip_path=str(tmp_path / "clip.mp4"),
            audio_path=str(tmp_path / "voice.wav"),
            ass_path=str(tmp_path / "sub.ass"),
            meta_ctx=valid_ctx,
            width=1080,
            height=1920,
            fps=30,
        )
    assert exc_ffmpeg.value.code == ErrorCode.E4003_FFMPEG_EXEC_FAILED
    assert exc_ffmpeg.value.stage == PipelineStage.SUBTITLE_ASSEMBLY

    # 5. QC failure with fail_on_qc_error=True -> E5001_QC_DURATION_FAIL
    bad_qc_runner = FakeSubprocessRunner(ffprobe_json=BAD_DURATION_FFPROBE_JSON)
    with (
        RuntimeRegistry.override(subprocess_runner=bad_qc_runner),
        pytest.raises(OperatingError) as exc_qc,
    ):
        CSQualityCheck().execute(
            video_path=str(tmp_path / "video.mp4"),
            meta_ctx=valid_ctx,
            fail_on_qc_error=True,
        )
    assert exc_qc.value.code == ErrorCode.E5001_QC_DURATION_FAIL
    assert exc_qc.value.stage == PipelineStage.QC_CHECK


def test_publish_package_node_declares_comfyui_output_node() -> None:
    """Terminal publish node must declare OUTPUT_NODE=True so ComfyUI /prompt executes it."""
    assert getattr(CSBuildPublishPackage, "OUTPUT_NODE", False) is True
