"""Static validator for ComfyUI API-format workflows (*_api.json) without ComfyUI imports."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import assert_no_exposed_secret
from operating.core.schemas import validate_pinned_model_id

FORBIDDEN_WORKFLOW_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "secret_key",
        "secret",
        "app_secret",
        "password",
        "bearer_token",
        "authorization",
        "private_key",
    }
)


def _extract_input_type(spec_tuple: Any) -> str | list[str]:
    if isinstance(spec_tuple, (tuple, list)) and spec_tuple:
        first = spec_tuple[0]
        if isinstance(first, list):
            return [str(choice) for choice in first]
        return str(first)
    return str(spec_tuple)


class NodeContractSpec(BaseModel):
    """Decoupled node I/O specification used by core workflow validation."""

    model_config = ConfigDict(extra="forbid")

    class_type: str = Field(min_length=1)
    required_inputs: dict[str, str | list[str]] = Field(default_factory=dict)
    optional_inputs: dict[str, str | list[str]] = Field(default_factory=dict)
    return_types: list[str] = Field(default_factory=list)

    @classmethod
    def from_input_types(
        cls,
        *,
        class_type: str,
        input_types: Mapping[str, Any],
        return_types: Sequence[str],
    ) -> NodeContractSpec:
        """Construct NodeContractSpec from a ComfyUI node's INPUT_TYPES() and RETURN_TYPES."""
        raw_req = input_types.get("required", {})
        raw_opt = input_types.get("optional", {})
        required_inputs = {
            str(name): _extract_input_type(defn) for name, defn in dict(raw_req).items()
        }
        optional_inputs = {
            str(name): _extract_input_type(defn) for name, defn in dict(raw_opt).items()
        }
        return cls(
            class_type=class_type,
            required_inputs=required_inputs,
            optional_inputs=optional_inputs,
            return_types=[str(t) for t in return_types],
        )


class WorkflowValidationReport(BaseModel):
    """Result of static workflow validation including topological execution order."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    node_count: int = Field(ge=1)
    execution_order: list[str]
    checked_models: list[str] = Field(default_factory=list)


def _is_edge_link(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], int)
        and not isinstance(value[1], bool)
    )


def _node_sort_key(node_id: str) -> tuple[int, int | str]:
    return (0, int(node_id)) if node_id.isdigit() else (1, node_id)


def _types_compatible(actual_type: str, expected_type: str | list[str]) -> bool:
    if isinstance(expected_type, list):
        return actual_type == "STRING"
    return expected_type == "*" or actual_type == "*" or actual_type == expected_type


def validate_workflow(
    workflow: Mapping[str, Any],
    node_specs: Mapping[str, NodeContractSpec],
) -> WorkflowValidationReport:
    """Validate node registration, required inputs, edge types, secrets, model pins, and DAG."""
    stage = PipelineStage.TOPIC_LOAD
    if not isinstance(workflow, Mapping) or not workflow:
        raise OperatingError(
            code=ErrorCode.E6001_WORKFLOW_INVALID,
            stage=stage,
            message="Workflow JSON must be a non-empty mapping of node_id -> node definition",
            retryable=False,
        )

    assert_no_exposed_secret(workflow)

    node_spec_by_id: dict[str, NodeContractSpec] = {}
    checked_models: list[str] = []

    # Pass 1: structure, secret key scan, node registration, and model pinning.
    for raw_node_id, node_def in workflow.items():
        node_id = str(raw_node_id)
        if not isinstance(node_def, Mapping):
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=stage,
                message=f"Workflow node '{node_id}' definition must be an object",
                retryable=False,
                details={"node_id": node_id},
            )
        class_type = node_def.get("class_type")
        raw_inputs = node_def.get("inputs")
        if not isinstance(class_type, str) or not isinstance(raw_inputs, Mapping):
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=stage,
                message=f"Workflow node '{node_id}' requires 'class_type' and 'inputs' mapping",
                retryable=False,
                details={"node_id": node_id},
            )

        for inp_key in raw_inputs:
            if str(inp_key).lower() in FORBIDDEN_WORKFLOW_SECRET_KEYS:
                raise OperatingError(
                    code=ErrorCode.E1002_SECRET_EXPOSED,
                    stage=stage,
                    message=(
                        f"Workflow node '{node_id}' contains forbidden secret input '{inp_key}'"
                    ),
                    retryable=False,
                    details={"node_id": node_id, "input_name": str(inp_key)},
                )

        spec = node_specs.get(class_type)
        if spec is None:
            raise OperatingError(
                code=ErrorCode.E6002_NODE_NOT_REGISTERED,
                stage=stage,
                message=f"Workflow node '{node_id}' references unregistered class '{class_type}'",
                retryable=False,
                details={"node_id": node_id, "class_type": class_type},
            )
        node_spec_by_id[node_id] = spec

        if "model_id" in raw_inputs and not _is_edge_link(raw_inputs["model_id"]):
            pinned = validate_pinned_model_id(str(raw_inputs["model_id"]), stage=stage)
            checked_models.append(pinned)

    # Pass 2: required inputs, edge target & slot type compatibility, and adjacency graph.
    adjacency: dict[str, list[str]] = {str(nid): [] for nid in workflow}
    in_degree: dict[str, int] = {str(nid): 0 for nid in workflow}

    for raw_node_id, node_def in workflow.items():
        node_id = str(raw_node_id)
        spec = node_spec_by_id[node_id]
        node_inputs: Mapping[str, Any] = node_def["inputs"]

        for req_name in spec.required_inputs:
            if req_name not in node_inputs or node_inputs[req_name] is None:
                raise OperatingError(
                    code=ErrorCode.E6003_REQUIRED_INPUT_UNWIRED,
                    stage=stage,
                    message=(
                        f"Workflow node '{node_id}' ({spec.class_type}) missing required "
                        f"input '{req_name}'"
                    ),
                    retryable=False,
                    details={"node_id": node_id, "input_name": req_name},
                )

        all_expected = {**spec.optional_inputs, **spec.required_inputs}
        for inp_name, inp_val in node_inputs.items():
            expected_type = all_expected.get(str(inp_name))
            if expected_type is None:
                raise OperatingError(
                    code=ErrorCode.E6001_WORKFLOW_INVALID,
                    stage=stage,
                    message=(
                        f"Workflow node '{node_id}' ({spec.class_type}) has undeclared "
                        f"input '{inp_name}'"
                    ),
                    retryable=False,
                    details={"node_id": node_id, "input_name": str(inp_name)},
                )

            if _is_edge_link(inp_val):
                src_id, slot_idx = str(inp_val[0]), int(inp_val[1])
                if src_id not in node_spec_by_id:
                    raise OperatingError(
                        code=ErrorCode.E6003_REQUIRED_INPUT_UNWIRED,
                        stage=stage,
                        message=(
                            f"Workflow node '{node_id}' input '{inp_name}' links to unknown "
                            f"source node '{src_id}'"
                        ),
                        retryable=False,
                        details={"node_id": node_id, "source_node_id": src_id},
                    )
                src_spec = node_spec_by_id[src_id]
                if not (0 <= slot_idx < len(src_spec.return_types)):
                    raise OperatingError(
                        code=ErrorCode.E6003_REQUIRED_INPUT_UNWIRED,
                        stage=stage,
                        message=(
                            f"Workflow node '{node_id}' input '{inp_name}' references out-of-range "
                            f"slot {slot_idx} on node '{src_id}'"
                        ),
                        retryable=False,
                        details={
                            "node_id": node_id,
                            "source_node_id": src_id,
                            "slot_index": slot_idx,
                        },
                    )
                actual_type = src_spec.return_types[slot_idx]
                if not _types_compatible(actual_type, expected_type):
                    raise OperatingError(
                        code=ErrorCode.E6003_REQUIRED_INPUT_UNWIRED,
                        stage=stage,
                        message=(
                            f"Type mismatch on node '{node_id}' input '{inp_name}': "
                            f"expected {expected_type}, got {actual_type}"
                        ),
                        retryable=False,
                        details={
                            "node_id": node_id,
                            "input_name": str(inp_name),
                            "expected_type": expected_type,
                            "actual_type": actual_type,
                        },
                    )
                adjacency[src_id].append(node_id)
                in_degree[node_id] += 1
            else:
                if isinstance(expected_type, str) and expected_type.startswith("CS_"):
                    raise OperatingError(
                        code=ErrorCode.E6003_REQUIRED_INPUT_UNWIRED,
                        stage=stage,
                        message=(
                            f"Workflow node '{node_id}' custom-typed input '{inp_name}' "
                            f"({expected_type}) must be wired to an upstream node"
                        ),
                        retryable=False,
                        details={"node_id": node_id, "input_name": str(inp_name)},
                    )
                if isinstance(expected_type, list) and str(inp_val) not in expected_type:
                    raise OperatingError(
                        code=ErrorCode.E6001_WORKFLOW_INVALID,
                        stage=stage,
                        message=(
                            f"Workflow node '{node_id}' input '{inp_name}' value {inp_val!r} "
                            f"not in allowed choices {expected_type}"
                        ),
                        retryable=False,
                        details={"node_id": node_id, "input_name": str(inp_name)},
                    )

    # Pass 3: Kahn topological sort to verify acyclicity and deterministic execution order.
    ready = deque(sorted((nid for nid, deg in in_degree.items() if deg == 0), key=_node_sort_key))
    execution_order: list[str] = []

    while ready:
        current = ready.popleft()
        execution_order.append(current)
        newly_ready: list[str] = []
        for neighbor in adjacency[current]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                newly_ready.append(neighbor)
        for nxt in sorted(newly_ready, key=_node_sort_key):
            ready.append(nxt)

    if len(execution_order) != len(workflow):
        raise OperatingError(
            code=ErrorCode.E6001_WORKFLOW_INVALID,
            stage=stage,
            message="Workflow graph contains a cycle and is not a valid DAG",
            retryable=False,
            details={"visited_count": len(execution_order), "node_count": len(workflow)},
        )

    return WorkflowValidationReport(
        passed=True,
        node_count=len(workflow),
        execution_order=execution_order,
        checked_models=checked_models,
    )
