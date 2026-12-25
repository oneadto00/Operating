"""Stage 07 ComfyUI custom node: 4-dimensional media probing and quality control gate."""

from __future__ import annotations

import time
from typing import Any

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_text
from operating.core.media import parse_probe_outputs
from operating.core.qc import evaluate_qc
from operating.core.schemas import StepExecutionMetric
from operating.nodes.base import (
    MetaContext,
    RuntimeRegistry,
    elapsed_ms,
    log_node_complete,
)


class CSQualityCheck:
    """Thin ComfyUI wrapper probing assembled video and enforcing 4D QC thresholds."""

    CATEGORY = "CourseShorts/07_QC"
    FUNCTION = "execute"
    RETURN_TYPES = ("CS_QC_REPORT", "CS_META_CTX")
    RETURN_NAMES = ("qc_report", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "video_path": ("STRING",),
                "meta_ctx": ("CS_META_CTX",),
                "fail_on_qc_error": ("BOOLEAN", {"default": True}),
            }
        }

    def execute(
        self,
        video_path: str,
        meta_ctx: str,
        fail_on_qc_error: bool,
    ) -> tuple[str, str]:
        """Probe video metrics via ffprobe/ffmpeg, run evaluate_qc, and enforce gate policy."""
        started = time.monotonic()
        stage = PipelineStage.QC_CHECK
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        ffprobe_res = runtime.subprocess_runner.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                video_path,
            ],
            stage=stage,
        )
        if ffprobe_res.returncode != 0:
            raise OperatingError(
                code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
                stage=stage,
                message=f"ffprobe failed: {redact_text(ffprobe_res.stderr[:300])}",
                retryable=True,
                details={"returncode": ffprobe_res.returncode},
            )

        black_res = runtime.subprocess_runner.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-i",
                video_path,
                "-vf",
                "blackdetect=d=0.1:pix_th=0.10",
                "-an",
                "-f",
                "null",
                "-",
            ],
            stage=stage,
        )
        if black_res.returncode != 0:
            raise OperatingError(
                code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
                stage=stage,
                message=f"ffmpeg blackdetect failed: {redact_text(black_res.stderr[:300])}",
                retryable=True,
                details={"returncode": black_res.returncode},
            )

        loud_res = runtime.subprocess_runner.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-i",
                video_path,
                "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                "-vn",
                "-f",
                "null",
                "-",
            ],
            stage=stage,
        )
        if loud_res.returncode != 0:
            raise OperatingError(
                code=ErrorCode.E4004_MEDIA_PROBE_FAILED,
                stage=stage,
                message=f"ffmpeg loudnorm probe failed: {redact_text(loud_res.stderr[:300])}",
                retryable=True,
                details={"returncode": loud_res.returncode},
            )

        stats = parse_probe_outputs(ffprobe_res.stdout, black_res.stderr, loud_res.stderr)
        qc_report = evaluate_qc(stats)
        first_error = next((c.error_code for c in qc_report.checks if c.error_code), None)

        dur_ms = elapsed_ms(started)
        step = StepExecutionMetric(
            stage=stage,
            model_id="local-qc-v1",
            seed=0,
            params={"passed": qc_report.passed, "fail_on_qc_error": fail_on_qc_error},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok" if qc_report.passed else "failed",
            error_code=first_error,
        )
        updated_ctx = ctx.with_step(step)

        if not qc_report.passed and fail_on_qc_error:
            failed_dims = [c.dimension for c in qc_report.checks if not c.passed]
            raise OperatingError(
                code=first_error or ErrorCode.E5001_QC_DURATION_FAIL,
                stage=stage,
                message=f"Video failed 4D quality control on dimensions: {', '.join(failed_dims)}",
                retryable=False,
                details={
                    "failed_dimensions": failed_dims,
                    "checks": [c.model_dump(mode="json") for c in qc_report.checks],
                },
            )

        log_node_complete(stage, "CSQualityCheck", ctx.task_id, dur_ms)
        return (qc_report.model_dump_json(), updated_ctx.to_json())
