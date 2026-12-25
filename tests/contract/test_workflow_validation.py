"""Contract tests validating all workflows/*_api.json files and negative security/topology cases."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from operating.config.errors import ErrorCode, OperatingError
from operating.core.workflow.validator import NodeContractSpec, validate_workflow
from operating.nodes import NODE_CLASS_MAPPINGS

WORKFLOWS_DIR = Path(__file__).resolve().parents[2] / "workflows"


def _build_registered_node_specs() -> dict[str, NodeContractSpec]:
    specs: dict[str, NodeContractSpec] = {}
    for class_type, node_cls in NODE_CLASS_MAPPINGS.items():
        specs[class_type] = NodeContractSpec.from_input_types(
            class_type=class_type,
            input_types=node_cls.INPUT_TYPES(),
            return_types=node_cls.RETURN_TYPES,
        )
    return specs


def _load_primary_workflow() -> dict[str, Any]:
    path = WORKFLOWS_DIR / "course_short_v1_api.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_all_repository_api_workflows_pass_static_validation() -> None:
    workflow_files = sorted(WORKFLOWS_DIR.glob("*_api.json"))
    assert workflow_files, "Expected at least one workflows/*_api.json file"

    node_specs = _build_registered_node_specs()
    for wf_path in workflow_files:
        workflow = json.loads(wf_path.read_text(encoding="utf-8"))
        report = validate_workflow(workflow, node_specs)
        assert report.passed is True
        assert report.node_count == len(workflow)
        assert len(report.execution_order) == len(workflow)
        assert report.checked_models


def test_unregistered_node_class_type_raises_e6002() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    wf["99"] = {"class_type": "CSNonExistentNode", "inputs": {}}

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E6002_NODE_NOT_REGISTERED


def test_missing_required_input_raises_e6003() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    del wf["3"]["inputs"]["script"]

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E6003_REQUIRED_INPUT_UNWIRED


def test_incompatible_edge_type_raises_e6003() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    # Node "1" slot 0 outputs CS_TOPIC, whereas node "4".inputs.script expects CS_SCRIPT.
    wf["4"]["inputs"]["script"] = ["1", 0]

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E6003_REQUIRED_INPUT_UNWIRED


def test_injected_secret_field_raises_e1002() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    wf["2"]["inputs"]["api_key"] = "DUMMY_LEAKED_KEY"

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E1002_SECRET_EXPOSED


def test_floating_model_version_raises_e1003() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    wf["2"]["inputs"]["model_id"] = "doubao-pro:latest"

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E1003_MODEL_UNPINNED


def test_cyclic_workflow_graph_raises_e6001() -> None:
    wf = copy.deepcopy(_load_primary_workflow())
    # Introduce a cycle: node "2" depends on node "3" while node "3" depends on node "2".
    wf["2"]["inputs"]["meta_ctx"] = ["3", 2]

    with pytest.raises(OperatingError) as exc_info:
        validate_workflow(wf, _build_registered_node_specs())

    assert exc_info.value.code == ErrorCode.E6001_WORKFLOW_INVALID
