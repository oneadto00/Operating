"""Stage 01 ComfyUI custom node: validate human-approved topic and initialize MetaContext."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_text
from operating.core.schemas import StepExecutionMetric, validate_approved_topic
from operating.nodes.base import MetaContext, elapsed_ms, log_node_complete


class CSLoadApprovedTopic:
    """Load and validate a human-approved course topic JSON payload."""

    CATEGORY = "CourseShorts/01_Input"
    FUNCTION = "execute"
    RETURN_TYPES = ("CS_TOPIC", "CS_META_CTX")
    RETURN_NAMES = ("topic", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "topic_json": ("STRING", {"multiline": True}),
                "task_id": ("STRING", {"default": "task-001"}),
                "batch_id": ("STRING", {"default": "batch-001"}),
                "output_root": ("STRING", {"default": "outputs"}),
            }
        }

    def execute(
        self,
        topic_json: str,
        task_id: str,
        batch_id: str,
        output_root: str,
    ) -> tuple[str, str]:
        """Validate approved topic, prepare task work_dir, and emit topic + MetaContext JSON."""
        started = time.monotonic()
        try:
            raw_payload = json.loads(topic_json)
        except json.JSONDecodeError as exc:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"topic_json is not valid JSON: {redact_text(str(exc))}",
                retryable=False,
            ) from exc

        if not isinstance(raw_payload, dict):
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message="topic_json must decode to a JSON object",
                retryable=False,
            )

        try:
            topic = validate_approved_topic(raw_payload)
        except OperatingError:
            raise
        except ValidationError as exc:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"ApprovedTopic validation failed: {redact_text(str(exc))}",
                retryable=False,
            ) from exc

        work_dir = Path(output_root) / batch_id / task_id
        work_dir.mkdir(parents=True, exist_ok=True)
        dur_ms = elapsed_ms(started)
        step = StepExecutionMetric(
            stage=PipelineStage.TOPIC_LOAD,
            model_id="local-topic-v1",
            seed=0,
            params={"topic_id": topic.topic_id},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok",
        )
        meta_ctx = MetaContext(
            task_id=task_id,
            batch_id=batch_id,
            topic_id=topic.topic_id,
            topic_title=topic.title,
            visual_style=topic.visual_style,
            work_dir=str(work_dir),
            steps=[step],
        )
        log_node_complete(PipelineStage.TOPIC_LOAD, "CSLoadApprovedTopic", task_id, dur_ms)
        return (topic.model_dump_json(), meta_ctx.to_json())
