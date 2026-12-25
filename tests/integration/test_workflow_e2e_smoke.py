"""End-to-end offline workflow smoke test executing workflows/course_short_v1_api.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.fixtures.mock_clients import (
    TINY_MP4_BYTES,
    TINY_PNG_BYTES,
    build_dummy_settings,
    build_sample_approved_topic_dict,
    create_ark_mock_transport,
    create_doubao_tts_mock_transport,
    create_volc_visual_mock_transport,
)

from operating.clients import ArkClient, DoubaoTTSClient, VolcVisualClient
from operating.clients.base import RetryPolicy
from operating.config.errors import PipelineStage
from operating.core.schemas import ApprovedTopic
from operating.core.workflow import (
    NodeContractSpec,
    WorkflowRuntimeParams,
    inject_runtime_params,
    validate_publish_package,
    validate_workflow,
)
from operating.nodes import NODE_CLASS_MAPPINGS
from operating.nodes.base import CommandResult, RuntimeRegistry

WORKFLOW_PATH = Path(__file__).resolve().parents[2] / "workflows" / "course_short_v1_api.json"
META_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "meta.schema.json"

SMOKE_FFPROBE_JSON = json.dumps(
    {
        "streams": [
            {
                "codec_type": "video",
                "width": 1080,
                "height": 1920,
                "r_frame_rate": "30/1",
                "duration": "45.000",
                "start_time": "0.000",
            },
            {
                "codec_type": "audio",
                "duration": "45.015",
                "start_time": "0.000",
            },
        ],
        "format": {"duration": "45.015"},
    }
)

SMOKE_LOUDNORM_STDERR = """
[Parsed_loudnorm_0 @ 0x1]
{
    "input_i" : "-16.1",
    "input_tp" : "-1.9",
    "input_lra" : "6.0",
    "input_thresh" : "-26.8"
}
"""


class SmokeMediaRunner:
    """Offline subprocess runner simulating FFmpeg assembly/cover and ffprobe/QC probes."""

    def run(self, command: list[str], *, stage: PipelineStage) -> CommandResult:
        _ = stage
        binary = command[0]
        if binary == "ffprobe":
            return CommandResult(returncode=0, stdout=SMOKE_FFPROBE_JSON, stderr="")
        if binary == "ffmpeg":
            joined = " ".join(command)
            if "blackdetect" in joined:
                return CommandResult(returncode=0, stdout="", stderr="")
            if "print_format=json" in joined:
                return CommandResult(returncode=0, stdout="", stderr=SMOKE_LOUDNORM_STDERR)
            out_path = Path(command[-1])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(TINY_PNG_BYTES if out_path.suffix == ".png" else TINY_MP4_BYTES)
            return CommandResult(returncode=0, stdout="", stderr="ok")
        return CommandResult(returncode=1, stdout="", stderr=f"unexpected command: {binary}")


def _execute_comfyui_api_workflow(
    workflow: dict[str, Any],
    execution_order: list[str],
) -> dict[str, tuple[Any, ...]]:
    """Minimal topological evaluator executing a ComfyUI API graph via NODE_CLASS_MAPPINGS."""
    node_outputs: dict[str, tuple[Any, ...]] = {}

    for node_id in execution_order:
        node_def = workflow[node_id]
        class_type = node_def["class_type"]
        node_cls = NODE_CLASS_MAPPINGS[class_type]
        node_instance = node_cls()

        resolved_kwargs: dict[str, Any] = {}
        for input_name, raw_val in node_def["inputs"].items():
            if (
                isinstance(raw_val, list)
                and len(raw_val) == 2
                and isinstance(raw_val[0], str)
                and isinstance(raw_val[1], int)
            ):
                src_id, slot_idx = raw_val
                resolved_kwargs[input_name] = node_outputs[src_id][slot_idx]
            else:
                resolved_kwargs[input_name] = raw_val

        fn = getattr(node_instance, node_cls.FUNCTION)
        result = fn(**resolved_kwargs)
        if isinstance(result, dict) and "result" in result:
            unpacked = result["result"]
            assert isinstance(unpacked, tuple), (
                f"Node {node_id} ({class_type}) 'result' must be a tuple"
            )
            node_outputs[node_id] = unpacked
        else:
            assert isinstance(result, tuple), f"Node {node_id} ({class_type}) must return a tuple"
            node_outputs[node_id] = result

    return node_outputs


def test_workflow_e2e_offline_smoke_produces_valid_publish_package(tmp_path: Path) -> None:
    template_workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    node_specs = {
        class_type: NodeContractSpec.from_input_types(
            class_type=class_type,
            input_types=node_cls.INPUT_TYPES(),
            return_types=node_cls.RETURN_TYPES,
        )
        for class_type, node_cls in NODE_CLASS_MAPPINGS.items()
    }

    topic = ApprovedTopic.model_validate(build_sample_approved_topic_dict())
    params = WorkflowRuntimeParams(
        topic=topic,
        task_id="smoke-task-001",
        batch_id="smoke-batch-001",
        output_root=str(tmp_path),
        base_seed=20261225,
    )
    runtime_workflow = inject_runtime_params(template_workflow, params)

    validation_report = validate_workflow(runtime_workflow, node_specs)
    assert validation_report.passed is True

    settings = build_dummy_settings()
    policy = RetryPolicy(max_retries=0, base_delay_sec=0.0)
    ark = ArkClient(
        settings,
        transport=create_ark_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    tts = DoubaoTTSClient(
        settings,
        transport=create_doubao_tts_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    visual = VolcVisualClient(
        settings,
        transport=create_volc_visual_mock_transport(),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )

    with RuntimeRegistry.override(
        settings=settings,
        ark_client=ark,
        doubao_tts_client=tts,
        volc_visual_client=visual,
        subprocess_runner=SmokeMediaRunner(),
    ):
        outputs = _execute_comfyui_api_workflow(
            runtime_workflow,
            validation_report.execution_order,
        )

    package_dir_str, meta_json_str = outputs["11"]
    package_dir = Path(package_dir_str)
    meta_json_path = Path(meta_json_str)

    manifest = validate_publish_package(package_dir)
    assert manifest.task_id == "smoke-task-001"
    assert manifest.topic_id == topic.topic_id
    assert manifest.disclosure.ai_generated is True

    meta_data = json.loads(meta_json_path.read_text(encoding="utf-8"))
    meta_schema = json.loads(META_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(meta_data.keys()) == set(meta_schema["required"])
    assert meta_data["qc_result"]["passed"] is True
    assert meta_data["compliance_result"]["passed"] is True

    # Verify all 8 pipeline stages are captured via the serial meta_ctx chain.
    recorded_stages = {step["stage"] for step in meta_data["steps"]}
    expected_stages = {stage.value for stage in PipelineStage}
    assert recorded_stages == expected_stages
    assert len(meta_data["steps"]) == 11
    assert meta_data["total_cost_cny"] > 0.0
