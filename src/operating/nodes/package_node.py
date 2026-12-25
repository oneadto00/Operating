"""Stage 08 ComfyUI custom node: package artifacts, disclosure copy, and redacted meta.json."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.cost import build_meta_record, write_meta_json
from operating.core.schemas import (
    ApprovedTopic,
    ComplianceReport,
    CourseScript,
    PublishPackageManifest,
    QCReport,
    StepExecutionMetric,
)
from operating.nodes.base import (
    MetaContext,
    elapsed_ms,
    log_node_complete,
    parse_model_json,
)


def _copy_required_artifact(src: Path, dst: Path, *, label: str) -> None:
    if not src.is_file() or src.stat().st_size == 0:
        raise OperatingError(
            code=ErrorCode.E6004_NODE_EXEC_FAILED,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message=f"Required publish artifact '{label}' is missing or empty: {src}",
            retryable=False,
            details={"artifact": label},
        )
    if src.resolve() != dst.resolve():
        shutil.copy2(src, dst)


class CSBuildPublishPackage:
    """Thin ComfyUI wrapper producing a manual-review publish package with redacted meta.json."""

    CATEGORY = "CourseShorts/08_Output"
    FUNCTION = "execute"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("package_dir", "meta_json_path")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "topic": ("CS_TOPIC",),
                "script": ("CS_SCRIPT",),
                "compliance_report": ("CS_COMPLIANCE",),
                "qc_report": ("CS_QC_REPORT",),
                "video_path": ("STRING",),
                "cover_path": ("STRING",),
                "ass_path": ("STRING",),
                "meta_ctx": ("CS_META_CTX",),
            }
        }

    def execute(
        self,
        topic: str,
        script: str,
        compliance_report: str,
        qc_report: str,
        video_path: str,
        cover_path: str,
        ass_path: str,
        meta_ctx: str,
    ) -> dict[str, Any]:
        """Assemble publish_package directory with video, cover, subtitles, copy, and meta.json."""
        started = time.monotonic()
        stage = PipelineStage.PUBLISH_PACKAGE
        parsed_topic = parse_model_json(topic, ApprovedTopic, stage=stage, label="topic")
        parsed_script = parse_model_json(script, CourseScript, stage=stage, label="script")
        parsed_comp = parse_model_json(
            compliance_report,
            ComplianceReport,
            stage=stage,
            label="compliance_report",
        )
        parsed_qc = parse_model_json(qc_report, QCReport, stage=stage, label="qc_report")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)

        package_dir = Path(ctx.work_dir) / "publish_package"
        package_dir.mkdir(parents=True, exist_ok=True)

        dst_video = package_dir / "video.mp4"
        dst_cover = package_dir / "cover.png"
        dst_sub = package_dir / "subtitles.ass"
        dst_copy = package_dir / "copy.txt"
        dst_meta = package_dir / "meta.json"

        _copy_required_artifact(Path(video_path), dst_video, label="video.mp4")
        _copy_required_artifact(Path(cover_path), dst_cover, label="cover.png")
        _copy_required_artifact(Path(ass_path), dst_sub, label="subtitles.ass")

        disclosure = parsed_comp.disclosure
        copy_lines = [
            f"标题：{parsed_script.title}",
            f"导语：{parsed_script.hook}",
            f"简介：{parsed_script.caption_summary}",
            "",
            f"合规声明（{disclosure.regulation_ref}）：{disclosure.caption_notice}",
        ]
        dst_copy.write_text("\n".join(copy_lines) + "\n", encoding="utf-8")

        dur_ms = elapsed_ms(started)
        final_step = StepExecutionMetric(
            stage=stage,
            model_id="local-package-v1",
            seed=0,
            params={"package_dir": str(package_dir)},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok",
        )
        final_ctx = ctx.with_step(final_step)

        meta_record = build_meta_record(
            task_id=final_ctx.task_id,
            batch_id=final_ctx.batch_id,
            topic_id=parsed_topic.topic_id,
            topic_title=parsed_topic.title,
            template_version=final_ctx.template_version,
            prompt_version=final_ctx.prompt_version,
            prompt_sha256=final_ctx.prompt_sha256,
            steps=final_ctx.steps,
            compliance_result=parsed_comp,
            qc_result=parsed_qc,
            ai_disclosure=disclosure,
        )
        write_meta_json(meta_record, dst_meta)

        PublishPackageManifest(
            task_id=final_ctx.task_id,
            topic_id=parsed_topic.topic_id,
            video_file=dst_video.name,
            cover_file=dst_cover.name,
            subtitle_file=dst_sub.name,
            copy_file=dst_copy.name,
            meta_file=dst_meta.name,
            disclosure=disclosure,
        )

        log_node_complete(stage, "CSBuildPublishPackage", final_ctx.task_id, dur_ms)
        return {
            "ui": {
                "package_dir": [str(package_dir)],
                "meta_json_path": [str(dst_meta)],
            },
            "result": (str(package_dir), str(dst_meta)),
        }
