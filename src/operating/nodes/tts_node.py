"""Stage 04 ComfyUI custom node: Doubao Speech TTS synthesis with subtitle timestamps."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from operating.config.errors import PipelineStage
from operating.core.schemas import CourseScript, StepExecutionMetric, SubtitleSegment
from operating.nodes.base import (
    MetaContext,
    RuntimeRegistry,
    compute_is_changed_hash,
    log_node_complete,
    parse_model_json,
)

_SEGMENTS_ADAPTER = TypeAdapter(list[SubtitleSegment])


class CSDoubaoTTS:
    """Thin ComfyUI wrapper synthesizing narration audio and SubtitleSegment cues."""

    CATEGORY = "CourseShorts/04_Audio"
    FUNCTION = "execute"
    RETURN_TYPES = ("STRING", "CS_SUBTITLE_SEGMENTS", "CS_META_CTX")
    RETURN_NAMES = ("audio_path", "subtitle_segments", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "script": ("CS_SCRIPT",),
                "meta_ctx": ("CS_META_CTX",),
                "model_id": ("STRING", {"default": "doubao-tts-v1-202501"}),
                "voice_id": ("STRING", {"default": "zh_female_teaching_v1"}),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
                "speed": ("FLOAT", {"default": 1.0, "min": 0.5, "max": 2.0}),
            }
        }

    @classmethod
    def IS_CHANGED(
        cls,
        script: str,
        meta_ctx: str,
        model_id: str,
        voice_id: str,
        seed: int,
        speed: float,
    ) -> str:
        """Return deterministic SHA-256 cache signature for TTS generation."""
        _ = meta_ctx
        return compute_is_changed_hash(
            node="CSDoubaoTTS",
            script=script,
            model_id=model_id,
            voice_id=voice_id,
            seed=seed,
            speed=speed,
        )

    def execute(
        self,
        script: str,
        meta_ctx: str,
        model_id: str,
        voice_id: str,
        seed: int,
        speed: float,
    ) -> tuple[str, str, str]:
        """Synthesize audio file and aligned subtitle segments via DoubaoTTSClient."""
        stage = PipelineStage.TTS_AUDIO
        parsed_script = parse_model_json(script, CourseScript, stage=stage, label="script")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        narration_text = "\n".join(scene.narration for scene in parsed_script.scenes)
        result = runtime.get_doubao_tts_client().synthesize(
            text=narration_text,
            voice_id=voice_id,
            model_id=model_id,
            seed=seed,
            speed=speed,
        )

        work_dir = Path(ctx.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        audio_path = work_dir / f"voice.{result.audio_format}"
        audio_path.write_bytes(result.audio_bytes)

        segments_json = _SEGMENTS_ADAPTER.dump_json(result.segments).decode("utf-8")
        cost_cny = runtime.cost_estimator.estimate_tts_cost(
            model_id=result.model_id,
            characters=result.char_count,
        )
        step = StepExecutionMetric(
            stage=stage,
            model_id=result.model_id,
            seed=seed,
            params={
                "voice_id": voice_id,
                "speed": speed,
                "char_count": result.char_count,
                "duration_sec": result.duration_sec,
            },
            duration_ms=result.telemetry.duration_ms,
            retries=result.telemetry.retries,
            cost_cny=cost_cny,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSDoubaoTTS", ctx.task_id, result.telemetry.duration_ms)
        return (str(audio_path), segments_json, updated_ctx.to_json())
