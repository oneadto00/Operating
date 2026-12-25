"""Stage 06 ComfyUI custom node: deterministic ASS subtitle generator with AI disclosure."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from operating.config.errors import PipelineStage
from operating.core.media import ASSStyleConfig, generate_ass
from operating.core.schemas import ComplianceReport, StepExecutionMetric, SubtitleSegment
from operating.nodes.base import (
    MetaContext,
    elapsed_ms,
    log_node_complete,
    parse_list_json,
    parse_model_json,
)


class CSSubtitleGenerate:
    """Thin ComfyUI wrapper generating ASS subtitles with mandatory AIDisclosure layer."""

    CATEGORY = "CourseShorts/06_Assembly"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "CS_META_CTX")
    RETURN_NAMES = ("ass_path", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "subtitle_segments": ("CS_SUBTITLE_SEGMENTS",),
                "compliance_report": ("CS_COMPLIANCE",),
                "meta_ctx": ("CS_META_CTX",),
            }
        }

    def execute(
        self,
        subtitle_segments: str,
        compliance_report: str,
        meta_ctx: str,
    ) -> tuple[str, str]:
        """Generate deterministic ASS subtitle file containing AIDisclosure overlay."""
        started = time.monotonic()
        stage = PipelineStage.SUBTITLE_ASSEMBLY
        segments = parse_list_json(
            subtitle_segments,
            SubtitleSegment,
            stage=stage,
            label="subtitle_segments",
        )
        report = parse_model_json(
            compliance_report,
            ComplianceReport,
            stage=stage,
            label="compliance_report",
        )
        ctx = MetaContext.from_json(meta_ctx, stage=stage)

        ass_text = generate_ass(segments, ASSStyleConfig(), report.disclosure)
        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        ass_path = work_dir / "subtitles.ass"
        ass_path.write_text(ass_text, encoding="utf-8")

        dur_ms = elapsed_ms(started)
        step = StepExecutionMetric(
            stage=stage,
            model_id="local-ass-v1",
            seed=0,
            params={"segment_count": len(segments)},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSSubtitleGenerate", ctx.task_id, dur_ms)
        return (str(ass_path), updated_ctx.to_json())
