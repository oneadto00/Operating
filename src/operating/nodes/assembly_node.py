"""Stage 06 ComfyUI custom node: deterministic FFmpeg video assembly and cover extraction."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_text
from operating.core.media import (
    AssembleSpec,
    CoverSpec,
    build_assemble_command,
    build_cover_command,
)
from operating.core.schemas import StepExecutionMetric
from operating.nodes.base import (
    MetaContext,
    RuntimeRegistry,
    elapsed_ms,
    log_node_complete,
)


class CSFFmpegAssemble:
    """Thin ComfyUI wrapper assembling video, narration audio, BGM, ASS subtitles, and cover."""

    CATEGORY = "CourseShorts/06_Assembly"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "STRING", "CS_META_CTX")
    RETURN_NAMES = ("video_path", "cover_path", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "video_clip_path": ("STRING",),
                "audio_path": ("STRING",),
                "ass_path": ("STRING",),
                "meta_ctx": ("CS_META_CTX",),
                "width": ("INT", {"default": 1080, "min": 256, "max": 2048}),
                "height": ("INT", {"default": 1920, "min": 256, "max": 2048}),
                "fps": ("INT", {"default": 30, "min": 15, "max": 60}),
            },
            "optional": {
                "bgm_audio_path": ("STRING", {"default": ""}),
            },
        }

    def execute(
        self,
        video_clip_path: str,
        audio_path: str,
        ass_path: str,
        meta_ctx: str,
        width: int,
        height: int,
        fps: int,
        bgm_audio_path: str = "",
    ) -> tuple[str, str, str]:
        """Build deterministic FFmpeg argv commands and invoke injectable SubprocessRunner."""
        started = time.monotonic()
        stage = PipelineStage.SUBTITLE_ASSEMBLY
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        video_out = work_dir / "video.mp4"
        cover_out = work_dir / "cover.png"

        assemble_spec = AssembleSpec(
            video_path=video_clip_path,
            voice_audio_path=audio_path,
            subtitle_ass_path=ass_path,
            output_path=str(video_out),
            bgm_audio_path=bgm_audio_path.strip() or None,
            loop_video=True,
            width=width,
            height=height,
            fps=fps,
        )
        assemble_cmd = build_assemble_command(assemble_spec)
        assemble_res = runtime.subprocess_runner.run(assemble_cmd, stage=stage)
        if assemble_res.returncode != 0:
            raise OperatingError(
                code=ErrorCode.E4003_FFMPEG_EXEC_FAILED,
                stage=stage,
                message=(
                    f"FFmpeg assembly failed (exit={assemble_res.returncode}): "
                    f"{redact_text(assemble_res.stderr[:300])}"
                ),
                retryable=True,
                details={
                    "returncode": assemble_res.returncode,
                    "stderr": redact_text(assemble_res.stderr[:500]),
                },
            )

        cover_spec = CoverSpec(
            video_path=str(video_out),
            output_image_path=str(cover_out),
        )
        cover_cmd = build_cover_command(cover_spec)
        cover_res = runtime.subprocess_runner.run(cover_cmd, stage=stage)
        if cover_res.returncode != 0:
            raise OperatingError(
                code=ErrorCode.E4003_FFMPEG_EXEC_FAILED,
                stage=stage,
                message=(
                    f"FFmpeg cover extraction failed (exit={cover_res.returncode}): "
                    f"{redact_text(cover_res.stderr[:300])}"
                ),
                retryable=True,
                details={
                    "returncode": cover_res.returncode,
                    "stderr": redact_text(cover_res.stderr[:500]),
                },
            )

        dur_ms = elapsed_ms(started)
        step = StepExecutionMetric(
            stage=stage,
            model_id="local-ffmpeg-v1",
            seed=0,
            params={"width": width, "height": height, "fps": fps},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSFFmpegAssemble", ctx.task_id, dur_ms)
        return (str(video_out), str(cover_out), updated_ctx.to_json())
