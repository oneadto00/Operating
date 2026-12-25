"""Stage 02 ComfyUI custom node: render versioned script prompt and call Ark LLM."""

from __future__ import annotations

from typing import Any

from operating.config.errors import PipelineStage
from operating.core.prompts import PromptRenderer
from operating.core.schemas import ApprovedTopic, StepExecutionMetric
from operating.nodes.base import (
    MetaContext,
    RuntimeRegistry,
    compute_is_changed_hash,
    log_node_complete,
    parse_model_json,
)


class CSArkScriptGen:
    """Thin ComfyUI wrapper generating a CourseScript via Volcengine Ark."""

    CATEGORY = "CourseShorts/02_Script"
    FUNCTION = "execute"
    RETURN_TYPES = ("CS_SCRIPT", "CS_META_CTX")
    RETURN_NAMES = ("script", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "topic": ("CS_TOPIC",),
                "meta_ctx": ("CS_META_CTX",),
                "model_id": ("STRING", {"default": "doubao-pro-32k-241215"}),
                "prompt_version": ("STRING", {"default": "1.0.0"}),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
                "temperature": ("FLOAT", {"default": 0.2, "min": 0.0, "max": 1.0}),
            }
        }

    @classmethod
    def IS_CHANGED(
        cls,
        topic: str,
        meta_ctx: str,
        model_id: str,
        prompt_version: str,
        seed: int,
        temperature: float,
    ) -> str:
        """Return deterministic SHA-256 signature keyed by topic, model, prompt, and seed."""
        _ = meta_ctx
        return compute_is_changed_hash(
            node="CSArkScriptGen",
            topic=topic,
            model_id=model_id,
            prompt_version=prompt_version,
            seed=seed,
            temperature=temperature,
        )

    def execute(
        self,
        topic: str,
        meta_ctx: str,
        model_id: str,
        prompt_version: str,
        seed: int,
        temperature: float,
    ) -> tuple[str, str]:
        """Render course_script template, call ArkClient, and record script telemetry."""
        stage = PipelineStage.SCRIPT_GEN
        parsed_topic = parse_model_json(topic, ApprovedTopic, stage=stage, label="topic")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)
        runtime = RuntimeRegistry.current()

        renderer = PromptRenderer(runtime.prompts_root)
        rendered = renderer.render(
            "course_script",
            prompt_version,
            {
                "topic_title": parsed_topic.title,
                "target_audience": parsed_topic.target_audience,
                "duration_seconds": parsed_topic.target_duration_sec,
                "course_facts": [
                    f"[{fact.fact_id}] {fact.statement}" for fact in parsed_topic.course_facts
                ],
            },
        )

        result = runtime.get_ark_client().generate_script(
            topic=parsed_topic,
            rendered_prompt=rendered.content,
            model_id=model_id,
            seed=seed,
            temperature=temperature,
        )
        cost_cny = runtime.cost_estimator.estimate_llm_cost(
            model_id=result.model_id,
            input_tokens=result.prompt_tokens,
            output_tokens=result.completion_tokens,
        )
        step = StepExecutionMetric(
            stage=stage,
            model_id=result.model_id,
            seed=seed,
            params={
                "prompt_version": rendered.template_version,
                "temperature": temperature,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
            },
            duration_ms=result.telemetry.duration_ms,
            retries=result.telemetry.retries,
            cost_cny=cost_cny,
            status="ok",
        )
        updated_ctx = ctx.with_step(
            step,
            prompt_version=rendered.template_version,
            prompt_sha256=rendered.sha256,
        )
        log_node_complete(stage, "CSArkScriptGen", ctx.task_id, result.telemetry.duration_ms)
        return (result.script.model_dump_json(), updated_ctx.to_json())
