"""Stage 05 ComfyUI custom nodes: Seedream image, Seedance video, and Volc Visual processing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.prompts import PromptRenderer
from operating.core.schemas import CourseScript, StepExecutionMetric
from operating.nodes.base import (
    MetaContext,
    RuntimeRegistry,
    compute_is_changed_hash,
    log_node_complete,
    parse_model_json,
)


class CSArkSeedream:
    """Thin ComfyUI wrapper generating keyframe visuals via Volcengine Ark Seedream."""

    CATEGORY = "CourseShorts/05_Visual"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "CS_META_CTX")
    RETURN_NAMES = ("image_path", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "script": ("CS_SCRIPT",),
                "meta_ctx": ("CS_META_CTX",),
                "model_id": ("STRING", {"default": "doubao-seedream-3-0-t2i-250415"}),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
                "width": ("INT", {"default": 1080, "min": 256, "max": 2048}),
                "height": ("INT", {"default": 1920, "min": 256, "max": 2048}),
            }
        }

    @classmethod
    def IS_CHANGED(
        cls,
        script: str,
        meta_ctx: str,
        model_id: str,
        seed: int,
        width: int,
        height: int,
    ) -> str:
        """Return deterministic SHA-256 signature keyed by script, model, seed, and resolution."""
        _ = meta_ctx
        return compute_is_changed_hash(
            node="CSArkSeedream",
            script=script,
            model_id=model_id,
            seed=seed,
            width=width,
            height=height,
        )

    def execute(
        self,
        script: str,
        meta_ctx: str,
        model_id: str,
        seed: int,
        width: int,
        height: int,
    ) -> tuple[str, str]:
        """Render visual prompt, generate keyframe image via ArkClient, and save to work_dir."""
        stage = PipelineStage.VISUAL_GEN
        parsed_script = parse_model_json(script, CourseScript, stage=stage, label="script")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        image_scene = next(
            (s for s in parsed_script.scenes if s.media_type == "image"),
            parsed_script.scenes[0],
        )
        renderer = PromptRenderer(runtime.prompts_root)
        rendered_visual = renderer.render(
            "visual_prompt",
            "1.0.0",
            {
                "scene_description": image_scene.visual_prompt,
                "visual_style": ctx.visual_style,
                "aspect_ratio": f"{width}:{height}",
            },
        )

        result = runtime.get_ark_client().generate_image(
            prompt=rendered_visual.content,
            model_id=model_id,
            seed=seed,
            width=width,
            height=height,
        )
        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        ext = "jpg" if result.mime_type == "image/jpeg" else "png"
        image_path = work_dir / f"keyframe.{ext}"
        image_path.write_bytes(result.image_bytes)

        cost_cny = runtime.cost_estimator.estimate_image_cost(
            model_id=result.model_id,
            image_count=1,
        )
        step = StepExecutionMetric(
            stage=stage,
            model_id=result.model_id,
            seed=seed,
            params={"width": result.width, "height": result.height},
            duration_ms=result.telemetry.duration_ms,
            retries=result.telemetry.retries,
            cost_cny=cost_cny,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSArkSeedream", ctx.task_id, result.telemetry.duration_ms)
        return (str(image_path), updated_ctx.to_json())


class CSArkSeedance:
    """Thin ComfyUI wrapper generating video clips via Volcengine Ark Seedance."""

    CATEGORY = "CourseShorts/05_Visual"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "CS_META_CTX")
    RETURN_NAMES = ("video_clip_path", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "script": ("CS_SCRIPT",),
                "reference_image_path": ("STRING",),
                "meta_ctx": ("CS_META_CTX",),
                "model_id": ("STRING", {"default": "doubao-seedance-1-0-pro-250528"}),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
                "duration_sec": ("INT", {"default": 5, "min": 3, "max": 10}),
            }
        }

    @classmethod
    def IS_CHANGED(
        cls,
        script: str,
        reference_image_path: str,
        meta_ctx: str,
        model_id: str,
        seed: int,
        duration_sec: int,
    ) -> str:
        """Return deterministic SHA-256 signature keyed by script, ref image, model, and seed."""
        _ = meta_ctx
        return compute_is_changed_hash(
            node="CSArkSeedance",
            script=script,
            reference_image_path=reference_image_path,
            model_id=model_id,
            seed=seed,
            duration_sec=duration_sec,
        )

    def execute(
        self,
        script: str,
        reference_image_path: str,
        meta_ctx: str,
        model_id: str,
        seed: int,
        duration_sec: int,
    ) -> tuple[str, str]:
        """Generate video clip via ArkClient.generate_video and save MP4 to work_dir."""
        stage = PipelineStage.VISUAL_GEN
        parsed_script = parse_model_json(script, CourseScript, stage=stage, label="script")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        ref_bytes: bytes | None = None
        if reference_image_path.strip():
            ref_path = Path(reference_image_path)
            if not ref_path.is_file():
                raise OperatingError(
                    code=ErrorCode.E6004_NODE_EXEC_FAILED,
                    stage=stage,
                    message=f"Reference image file not found: {reference_image_path}",
                    retryable=False,
                )
            ref_bytes = ref_path.read_bytes()

        video_scene = next(
            (s for s in parsed_script.scenes if s.media_type == "video"),
            parsed_script.scenes[0],
        )
        result = runtime.get_ark_client().generate_video(
            prompt=video_scene.visual_prompt,
            model_id=model_id,
            seed=seed,
            duration_sec=duration_sec,
            reference_image_bytes=ref_bytes,
        )

        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        clip_path = work_dir / "video_clip.mp4"
        clip_path.write_bytes(result.video_bytes)

        cost_cny = runtime.cost_estimator.estimate_video_cost(
            model_id=result.model_id,
            duration_sec=result.duration_sec,
        )
        step = StepExecutionMetric(
            stage=stage,
            model_id=result.model_id,
            seed=seed,
            params={"duration_sec": result.duration_sec},
            duration_ms=result.telemetry.duration_ms,
            retries=result.telemetry.retries,
            cost_cny=cost_cny,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSArkSeedance", ctx.task_id, result.telemetry.duration_ms)
        return (str(clip_path), updated_ctx.to_json())


class CSVolcVisualProcess:
    """Thin ComfyUI wrapper invoking Volcengine Visual Intelligence enhance/safety_check."""

    CATEGORY = "CourseShorts/05_Visual"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "CS_META_CTX")
    RETURN_NAMES = ("processed_image_path", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "image_path": ("STRING",),
                "meta_ctx": ("CS_META_CTX",),
                "model_id": ("STRING", {"default": "volc-visual-enhance-v1-202501"}),
                "operation": (["enhance", "safety_check"],),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
            }
        }

    @classmethod
    def IS_CHANGED(
        cls,
        image_path: str,
        meta_ctx: str,
        model_id: str,
        operation: str,
        seed: int,
    ) -> str:
        """Return deterministic SHA-256 signature for visual processing."""
        _ = meta_ctx
        return compute_is_changed_hash(
            node="CSVolcVisualProcess",
            image_path=image_path,
            model_id=model_id,
            operation=operation,
            seed=seed,
        )

    def execute(
        self,
        image_path: str,
        meta_ctx: str,
        model_id: str,
        operation: Literal["enhance", "safety_check"],
        seed: int,
    ) -> tuple[str, str]:
        """Process image via VolcVisualClient and write output PNG into work_dir."""
        stage = PipelineStage.VISUAL_GEN
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        src_path = Path(image_path)
        if not src_path.is_file():
            raise OperatingError(
                code=ErrorCode.E6004_NODE_EXEC_FAILED,
                stage=stage,
                message=f"Input image file not found: {image_path}",
                retryable=False,
            )

        result = runtime.get_volc_visual_client().process_visual(
            image_bytes=src_path.read_bytes(),
            model_id=model_id,
            seed=seed,
            operation=operation,
        )

        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_path = work_dir / f"keyframe_{operation}.png"
        out_path.write_bytes(result.image_bytes)

        cost_cny = runtime.cost_estimator.estimate_image_cost(
            model_id=result.model_id,
            image_count=1,
        )
        step = StepExecutionMetric(
            stage=stage,
            model_id=result.model_id,
            seed=seed,
            params={"operation": operation},
            duration_ms=result.telemetry.duration_ms,
            retries=result.telemetry.retries,
            cost_cny=cost_cny,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSVolcVisualProcess", ctx.task_id, result.telemetry.duration_ms)
        return (str(out_path), updated_ctx.to_json())
