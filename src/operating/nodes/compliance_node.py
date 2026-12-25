"""Stage 03 ComfyUI custom node: offline compliance gate (words, facts, AI disclosure)."""

from __future__ import annotations

import time
from typing import Any

from operating.config.errors import PipelineStage
from operating.core.compliance import check_script_compliance, enforce_compliance_report
from operating.core.schemas import ApprovedTopic, CourseScript, StepExecutionMetric
from operating.nodes.base import (
    MetaContext,
    elapsed_ms,
    log_node_complete,
    parse_model_json,
    resolve_repo_relative_path,
)


class CSComplianceGate:
    """Thin ComfyUI wrapper enforcing Advertising Law, fact checks, and AI disclosure."""

    CATEGORY = "CourseShorts/03_Compliance"
    FUNCTION = "execute"
    RETURN_TYPES = ("CS_SCRIPT", "CS_COMPLIANCE", "CS_META_CTX")
    RETURN_NAMES = ("script", "compliance_report", "meta_ctx")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, dict[str, tuple[Any, ...]]]:
        return {
            "required": {
                "topic": ("CS_TOPIC",),
                "script": ("CS_SCRIPT",),
                "meta_ctx": ("CS_META_CTX",),
                "ruleset_path": ("STRING", {"default": "prompts/compliance/v1.0.0.json"}),
            }
        }

    def execute(
        self,
        topic: str,
        script: str,
        meta_ctx: str,
        ruleset_path: str,
    ) -> tuple[str, str, str]:
        """Run offline compliance checks and raise OperatingError on any blocking violation."""
        started = time.monotonic()
        stage = PipelineStage.COMPLIANCE_CHECK
        parsed_topic = parse_model_json(topic, ApprovedTopic, stage=stage, label="topic")
        parsed_script = parse_model_json(script, CourseScript, stage=stage, label="script")
        ctx = MetaContext.from_json(meta_ctx, stage=stage)

        resolved_ruleset = resolve_repo_relative_path(ruleset_path)
        report = check_script_compliance(
            topic=parsed_topic,
            script=parsed_script,
            ruleset_path=resolved_ruleset,
        )
        enforce_compliance_report(report)

        dur_ms = elapsed_ms(started)
        step = StepExecutionMetric(
            stage=stage,
            model_id="local-compliance-v1",
            seed=0,
            params={"ruleset_version": report.ruleset_version, "passed": report.passed},
            duration_ms=dur_ms,
            retries=0,
            cost_cny=0.0,
            status="ok",
        )
        updated_ctx = ctx.with_step(step)
        log_node_complete(stage, "CSComplianceGate", ctx.task_id, dur_ms)
        return (
            parsed_script.model_dump_json(),
            report.model_dump_json(),
            updated_ctx.to_json(),
        )
