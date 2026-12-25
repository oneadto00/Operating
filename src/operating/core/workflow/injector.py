"""Whitelisted runtime parameter injection and deterministic stage seed derivation."""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas import ApprovedTopic

_SEEDED_NODE_CLASSES: frozenset[str] = frozenset(
    {
        "CSArkScriptGen",
        "CSDoubaoTTS",
        "CSArkSeedream",
        "CSVolcVisualProcess",
        "CSArkSeedance",
    }
)

_LOCKED_DEFAULT_KEYS: frozenset[str] = frozenset(
    {
        "model_id",
        "prompt_version",
        "ruleset_path",
    }
)


class WorkflowRuntimeParams(BaseModel):
    """Strict runtime parameter whitelist allowed to be injected into workflow templates."""

    model_config = ConfigDict(extra="forbid")

    topic: ApprovedTopic
    task_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    batch_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    output_root: str = Field(default="outputs", min_length=1)
    base_seed: int = Field(ge=0, le=2147483647)
    bgm_audio_path: str = ""


def derive_stage_seed(base_seed: int, stage_name: str) -> int:
    """Derive a deterministic positive 31-bit integer seed for a workflow node/stage."""
    if base_seed < 0 or base_seed > 2147483647:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"base_seed must be in [0, 2147483647], got {base_seed}",
            retryable=False,
        )
    cleaned_stage = stage_name.strip()
    if not cleaned_stage:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="stage_name must be a non-empty string for seed derivation",
            retryable=False,
        )
    digest = hashlib.sha256(f"{base_seed}:{cleaned_stage}".encode()).digest()
    derived = int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
    return derived if derived > 0 else 1


def _is_edge_link(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], int)
        and not isinstance(value[1], bool)
    )


def _assert_structure_and_defaults_unchanged(
    original: Mapping[str, Any],
    patched: Mapping[str, Any],
) -> None:
    if set(original.keys()) != set(patched.keys()):
        raise OperatingError(
            code=ErrorCode.E6001_WORKFLOW_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="Runtime parameter injection altered workflow node set",
            retryable=False,
        )

    for node_id, orig_node in original.items():
        patched_node = patched[node_id]
        if orig_node.get("class_type") != patched_node.get("class_type"):
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Runtime parameter injection altered class_type of node '{node_id}'",
                retryable=False,
            )
        orig_inputs: Mapping[str, Any] = orig_node.get("inputs", {})
        patched_inputs: Mapping[str, Any] = patched_node.get("inputs", {})
        for key, orig_val in orig_inputs.items():
            if _is_edge_link(orig_val) and patched_inputs.get(key) != orig_val:
                raise OperatingError(
                    code=ErrorCode.E6001_WORKFLOW_INVALID,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=f"Runtime injection altered edge link '{key}' on node '{node_id}'",
                    retryable=False,
                )
            if key in _LOCKED_DEFAULT_KEYS and patched_inputs.get(key) != orig_val:
                raise OperatingError(
                    code=ErrorCode.E6001_WORKFLOW_INVALID,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=f"Runtime injection altered locked field '{key}' on node '{node_id}'",
                    retryable=False,
                )


def inject_runtime_params(
    template_workflow: Mapping[str, Any],
    params: WorkflowRuntimeParams,
) -> dict[str, Any]:
    """Deep-copy workflow template and inject strictly whitelisted runtime parameters only."""
    patched: dict[str, Any] = copy.deepcopy(dict(template_workflow))
    topic_node_found = False

    for node_id, node_def in patched.items():
        if not isinstance(node_def, dict) or not isinstance(node_def.get("inputs"), dict):
            continue
        class_type = str(node_def.get("class_type", ""))
        inputs: dict[str, Any] = node_def["inputs"]

        if class_type == "CSLoadApprovedTopic":
            topic_node_found = True
            inputs["topic_json"] = params.topic.model_dump_json()
            inputs["task_id"] = params.task_id
            inputs["batch_id"] = params.batch_id
            inputs["output_root"] = params.output_root
        elif class_type in _SEEDED_NODE_CLASSES:
            inputs["seed"] = derive_stage_seed(params.base_seed, f"{node_id}:{class_type}")
        elif class_type == "CSFFmpegAssemble":
            inputs["bgm_audio_path"] = params.bgm_audio_path

    if not topic_node_found:
        raise OperatingError(
            code=ErrorCode.E6001_WORKFLOW_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="Workflow template missing required CSLoadApprovedTopic entry node",
            retryable=False,
        )

    _assert_structure_and_defaults_unchanged(template_workflow, patched)
    return patched
