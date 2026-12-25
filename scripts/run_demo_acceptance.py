#!/usr/bin/env python3
"""Self-contained offline end-to-end Demo acceptance runner for Operating."""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import struct
import subprocess
import sys
import threading
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _candidate in (REPO_ROOT / "src", REPO_ROOT):
    if str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

import httpx  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from scripts.verify_repro_locks import verify_repro_locks  # noqa: E402

from operating.batch.cli import run_cli  # noqa: E402
from operating.clients.ark import ArkClient  # noqa: E402
from operating.clients.base import RetryPolicy  # noqa: E402
from operating.clients.comfyui import ComfyUIClient  # noqa: E402
from operating.clients.doubao_tts import DoubaoTTSClient  # noqa: E402
from operating.clients.volc_visual import VolcVisualClient  # noqa: E402
from operating.config.errors import ErrorCode, OperatingError, PipelineStage  # noqa: E402
from operating.config.redaction import SecretRedactor, redact_value  # noqa: E402
from operating.config.settings import OperatingSettings  # noqa: E402
from operating.core.compliance import REGULATION_TITLE, build_ai_disclosure  # noqa: E402
from operating.core.cost import build_meta_record, write_meta_json  # noqa: E402
from operating.core.hitl import (  # noqa: E402
    HITLGateController,
    HumanDecision,
    RejectionTracker,
    TemplateDiffManager,
)
from operating.core.schemas import (  # noqa: E402
    ApprovedTopic,
    ComplianceReport,
    QCCheckItem,
    QCReport,
    RejectionReasonTag,
    StepExecutionMetric,
)
from operating.core.workflow import (  # noqa: E402
    FORBIDDEN_WORKFLOW_SECRET_KEYS,
    NodeContractSpec,
    WorkflowRuntimeParams,
    inject_runtime_params,
    validate_publish_package,
    validate_workflow,
)
from operating.mcp.server import create_mcp_server, list_registered_tool_specs  # noqa: E402
from operating.nodes import NODE_CLASS_MAPPINGS  # noqa: E402
from operating.nodes.base import CommandResult, RuntimeRegistry  # noqa: E402

_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".pyright",
        "outputs",
        "logs",
        "tmp",
        "htmlcov",
        "build",
        "dist",
    }
)
_HARDCODED_ENV_RE = re.compile(
    r"""(?m)^[ \t]*(?:ARK_API_KEY|DOUBAO_TTS_ACCESS_TOKEN|VOLC_VISUAL_ACCESS_KEY|"""
    r"""VOLC_VISUAL_SECRET_KEY|FEISHU_APP_SECRET)[ \t]*=[ \t]*['"]?"""
    r"""(?![ \t]*(?:\r?\n|$)|<|\$\{|DUMMY_|TEST_|FAKE_|MOCK_)[^\s'"]{8,}"""
)
_FORBIDDEN_MCP_PATTERNS = (
    "publish_to_platform",
    "auto_publish",
    "auto_login",
    "render_direct",
    "mutate_workflow",
    "override_model",
)

_SMOKE_FFPROBE_JSON = json.dumps(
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
_SMOKE_LOUDNORM_STDERR = """
[Parsed_loudnorm_0 @ 0x1]
{
    "input_i" : "-16.1",
    "input_tp" : "-1.9",
    "input_lra" : "6.0",
    "input_thresh" : "-26.8"
}
"""


def _build_tiny_png() -> bytes:
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x20\x80\xe0")
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    )


def _build_tiny_wav(num_samples: int = 800, sample_rate: int = 16000) -> bytes:
    data = b"\x00\x00" * num_samples
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        len(data),
    )
    return header + data


_TINY_PNG = _build_tiny_png()
_TINY_WAV = _build_tiny_wav()
_TINY_MP4 = (
    b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
    b"\x00\x00\x00\x08free"
    b"\x00\x00\x00\x10mdat\x00\x01\x02\x03\x04\x05\x06\x07"
)


def _offline_settings() -> OperatingSettings:
    return OperatingSettings.model_validate(
        {
            "operating_env": "test",
            "operating_log_level": "WARNING",
            "operating_max_concurrency": 4,
            "operating_daily_budget_cny": 200.0,
            "comfyui_base_url": "http://127.0.0.1:8188",
            "comfyui_timeout_seconds": 60.0,
            "ark_api_key": SecretStr("DUMMY_ARK_KEY_ACCEPTANCE"),
            "ark_base_url": "https://ark.mock.local/api/v3",
            "doubao_tts_app_id": "DUMMY_DOUBAO_APP_ACCEPTANCE",
            "doubao_tts_access_token": SecretStr("DUMMY_DOUBAO_TOKEN_ACCEPTANCE"),
            "doubao_tts_cluster": "volcano_tts",
            "volc_visual_access_key": SecretStr("DUMMY_VOLC_AK_ACCEPTANCE"),
            "volc_visual_secret_key": SecretStr("DUMMY_VOLC_SK_ACCEPTANCE"),
            "volc_visual_region": "cn-north-1",
            "feishu_app_id": "DUMMY_FEISHU_APP_ACCEPTANCE",
            "feishu_app_secret": SecretStr("DUMMY_FEISHU_SECRET_ACCEPTANCE"),
            "feishu_bitable_app_token": "DUMMY_BITABLE_TOKEN",
            "feishu_topics_table_id": "tbl_topics_demo",
            "feishu_reviews_table_id": "tbl_reviews_demo",
        }
    )


def _sample_topic_dict(topic_id: str, title: str) -> dict[str, Any]:
    return {
        "topic_id": topic_id,
        "title": title,
        "target_audience": "Python 初学者",
        "target_duration_sec": 45,
        "visual_style": "简洁扁平教学卡片风",
        "approval_status": "approved",
        "approved_by": "editor_zhang",
        "approved_at": "2026-12-25T10:00:00Z",
        "course_facts": [
            {
                "fact_id": "fact-01",
                "source_doc": "python_basics_ch3.md",
                "statement": "列表推导式可在 1 行内完成遍历与条件过滤，代码更清晰易读。",
                "keywords": ["列表推导式", "遍历", "条件过滤"],
            },
            {
                "fact_id": "fact-02",
                "source_doc": "python_basics_ch3.md",
                "statement": "当嵌套超过 2 层时建议改写为常规 for 循环以保证可读性。",
                "keywords": ["嵌套", "for 循环", "可读性"],
            },
        ],
    }


def _sample_script_dict(topic_id: str, title: str) -> dict[str, Any]:
    return {
        "topic_id": topic_id,
        "title": title,
        "hook": "写循环总觉得冗长？先拆解列表推导式的核心三段结构。",
        "scenes": [
            {
                "scene_index": 1,
                "narration": "列表推导式可在 1 行内完成遍历与条件过滤，让代码结构清晰直观。",
                "visual_prompt": "教学代码卡片展示列表推导式语法结构",
                "estimated_duration_sec": 15.0,
                "media_type": "image",
            },
            {
                "scene_index": 2,
                "narration": "先写表达式，再写 for 遍历，最后补充 if 条件过滤即可完成筛选。",
                "visual_prompt": "三段式箭头拆解表达式遍历与条件过滤",
                "estimated_duration_sec": 15.0,
                "media_type": "video",
            },
            {
                "scene_index": 3,
                "narration": "记住边界原则：嵌套超过 2 层时建议改写为常规 for 循环以保证可读性。",
                "visual_prompt": "清晰教学对比卡片强调单层可读性原则",
                "estimated_duration_sec": 15.0,
                "media_type": "image",
            },
        ],
        "fact_claims": [
            {"fact_id": "fact-01", "claim_text": "列表推导式可在 1 行内完成遍历与条件过滤。"},
            {"fact_id": "fact-02", "claim_text": "嵌套超过 2 层时建议改写为常规 for 循环。"},
        ],
        "caption_summary": "3步掌握 Python 列表推导式核心结构与可读性边界。",
    }


class _OfflineMediaRunner:
    def run(self, command: list[str], *, stage: PipelineStage) -> CommandResult:
        _ = stage
        binary = command[0]
        if binary == "ffprobe":
            return CommandResult(returncode=0, stdout=_SMOKE_FFPROBE_JSON, stderr="")
        if binary == "ffmpeg":
            joined = " ".join(command)
            if "blackdetect" in joined:
                return CommandResult(returncode=0, stdout="", stderr="")
            if "print_format=json" in joined:
                return CommandResult(returncode=0, stdout="", stderr=_SMOKE_LOUDNORM_STDERR)
            out_path = Path(command[-1])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(_TINY_PNG if out_path.suffix == ".png" else _TINY_MP4)
            return CommandResult(returncode=0, stdout="", stderr="ok")
        return CommandResult(returncode=1, stdout="", stderr=f"unexpected command: {binary}")


def _check_workflow_validation(repo_root: Path) -> dict[str, Any]:
    wf_path = repo_root / "workflows" / "course_short_v1_api.json"
    workflow = json.loads(wf_path.read_text(encoding="utf-8"))
    node_specs = {
        class_type: NodeContractSpec.from_input_types(
            class_type=class_type,
            input_types=node_cls.INPUT_TYPES(),
            return_types=node_cls.RETURN_TYPES,
        )
        for class_type, node_cls in NODE_CLASS_MAPPINGS.items()
    }
    report = validate_workflow(workflow, node_specs)
    return {
        "node_count": report.node_count,
        "execution_order": report.execution_order,
        "checked_models": report.checked_models,
    }


def _check_single_package_smoke(repo_root: Path, output_dir: Path) -> dict[str, Any]:
    wf_path = repo_root / "workflows" / "course_short_v1_api.json"
    template_workflow = json.loads(wf_path.read_text(encoding="utf-8"))
    node_specs = {
        class_type: NodeContractSpec.from_input_types(
            class_type=class_type,
            input_types=node_cls.INPUT_TYPES(),
            return_types=node_cls.RETURN_TYPES,
        )
        for class_type, node_cls in NODE_CLASS_MAPPINGS.items()
    }

    topic = ApprovedTopic.model_validate(
        _sample_topic_dict("demo-topic-001", "三步拆解 Python 列表推导式")
    )
    smoke_root = output_dir / "single_smoke"
    runtime_wf = inject_runtime_params(
        template_workflow,
        WorkflowRuntimeParams(
            topic=topic,
            task_id="demo-smoke-001",
            batch_id="demo-single",
            output_root=str(smoke_root),
            base_seed=20261225,
        ),
    )
    wf_report = validate_workflow(runtime_wf, node_specs)
    settings = _offline_settings()
    policy = RetryPolicy(max_retries=0, base_delay_sec=0.0)

    def _ark_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/chat/completions"):
            script = _sample_script_dict(topic.topic_id, topic.title)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-demo",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(script, ensure_ascii=False),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 300},
                },
            )
        if path.endswith("/images/generations"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "b64_json": base64.b64encode(_TINY_PNG).decode("ascii"),
                            "mime_type": "image/png",
                            "width": 1080,
                            "height": 1920,
                        }
                    ]
                },
            )
        if path.endswith("/contents/generations/tasks"):
            return httpx.Response(
                200,
                json={
                    "id": "vid-demo-001",
                    "status": "succeeded",
                    "duration": 5.0,
                    "content": {
                        "video_url": (
                            "https://tos.demo.local/seedance/vid-demo-001.mp4?X-Tos-Signature=demo"
                        )
                    },
                },
            )
        if request.url.host == "tos.demo.local" and request.method == "GET":
            return httpx.Response(200, content=_TINY_MP4, headers={"Content-Type": "video/mp4"})
        return httpx.Response(404, json={"error": path})

    def _tts_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        frontend = {
            "words": [
                {"text": "第一段教学讲解。", "start_time": 0.0, "end_time": 15.0},
                {"text": "第二段语法拆解。", "start_time": 15.0, "end_time": 30.0},
                {"text": "第三段边界总结。", "start_time": 30.0, "end_time": 45.0},
            ]
        }
        return httpx.Response(
            200,
            json={
                "reqid": str(body.get("request", {}).get("reqid", "req-demo-001")),
                "code": 3000,
                "message": "Success",
                "data": base64.b64encode(_TINY_WAV).decode("ascii"),
                "addition": {
                    "duration": "45000",
                    "frontend": json.dumps(frontend, ensure_ascii=False),
                },
            },
        )

    def _visual_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 10000,
                "message": "Success",
                "data": {
                    "safe": True,
                    "binary_data_base64": [base64.b64encode(_TINY_PNG).decode("ascii")],
                },
            },
        )

    ark = ArkClient(
        settings,
        transport=httpx.MockTransport(_ark_handler),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    tts = DoubaoTTSClient(
        settings,
        transport=httpx.MockTransport(_tts_handler),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )
    visual = VolcVisualClient(
        settings,
        transport=httpx.MockTransport(_visual_handler),
        retry_policy=policy,
        sleep_fn=lambda _: None,
    )

    try:
        with RuntimeRegistry.override(
            settings=settings,
            ark_client=ark,
            doubao_tts_client=tts,
            volc_visual_client=visual,
            subprocess_runner=_OfflineMediaRunner(),
            prompts_root=repo_root / "prompts",
        ):
            outputs: dict[str, tuple[Any, ...]] = {}
            for node_id in wf_report.execution_order:
                node_def = runtime_wf[node_id]
                node_cls = NODE_CLASS_MAPPINGS[node_def["class_type"]]
                kwargs: dict[str, Any] = {}
                for inp_name, raw_val in node_def["inputs"].items():
                    if (
                        isinstance(raw_val, list)
                        and len(raw_val) == 2
                        and isinstance(raw_val[0], str)
                        and isinstance(raw_val[1], int)
                    ):
                        kwargs[inp_name] = outputs[raw_val[0]][raw_val[1]]
                    else:
                        kwargs[inp_name] = raw_val
                fn = getattr(node_cls(), node_cls.FUNCTION)
                raw_out = fn(**kwargs)
                unpacked = (
                    raw_out["result"]
                    if isinstance(raw_out, dict) and "result" in raw_out
                    else raw_out
                )
                outputs[node_id] = tuple(unpacked)
    finally:
        ark.close()
        tts.close()
        visual.close()

    pkg_dir_str, meta_path_str = outputs["11"]
    pkg_dir = Path(pkg_dir_str)
    manifest = validate_publish_package(pkg_dir)
    meta = json.loads(Path(meta_path_str).read_text(encoding="utf-8"))
    if len(meta["steps"]) != 11 or not meta["qc_result"]["passed"]:
        raise RuntimeError("Single package smoke failed meta step or QC verification")

    return {
        "task_id": manifest.task_id,
        "package_dir": str(pkg_dir),
        "steps_recorded": len(meta["steps"]),
        "total_cost_cny": meta["total_cost_cny"],
    }


def _materialize_mock_package(
    package_dir: Path,
    task_id: str,
    batch_id: str,
    topic_id: str,
    topic_title: str,
) -> Path:
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "video.mp4").write_bytes(_TINY_MP4)
    (package_dir / "cover.png").write_bytes(_TINY_PNG)
    (package_dir / "subtitles.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname\nStyle: AIDisclosure,Noto Sans CJK SC\n\n"
        "[Events]\nDialogue: 0,0:00:00.00,0:00:45.00,AIDisclosure,,0,0,0,,AI生成合成内容\n",
        encoding="utf-8",
    )
    disclosure = build_ai_disclosure()
    (package_dir / "copy.txt").write_text(
        f"标题：{topic_title}\n合规声明（{REGULATION_TITLE}）：{disclosure.caption_notice}\n",
        encoding="utf-8",
    )
    steps = [
        StepExecutionMetric(
            stage=PipelineStage.TOPIC_LOAD,
            model_id="local-topic-v1",
            seed=0,
            duration_ms=8,
            cost_cny=0.0,
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.SCRIPT_GEN,
            model_id="doubao-pro-32k-241215",
            seed=101,
            duration_ms=110,
            cost_cny=0.0036,
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.TTS_AUDIO,
            model_id="doubao-tts-v1-202501",
            seed=102,
            duration_ms=95,
            cost_cny=0.009,
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.VISUAL_GEN,
            model_id="doubao-seedance-1-0-pro-250528",
            seed=103,
            duration_ms=260,
            cost_cny=2.6,
            status="ok",
        ),
    ]
    meta = build_meta_record(
        task_id=task_id,
        batch_id=batch_id,
        topic_id=topic_id,
        topic_title=topic_title,
        template_version="v1.0.0",
        prompt_version="1.0.0",
        prompt_sha256="b" * 64,
        steps=steps,
        compliance_result=ComplianceReport(
            passed=True,
            ruleset_version="1.0.0",
            violations=[],
            disclosure=disclosure,
        ),
        qc_result=QCReport(
            passed=True,
            checks=[
                QCCheckItem(
                    dimension="duration",
                    passed=True,
                    measured_value=45.0,
                    threshold_desc="15.0..180.0",
                )
            ],
        ),
        ai_disclosure=disclosure,
    )
    meta_path = package_dir / "meta.json"
    write_meta_json(meta, meta_path)
    return meta_path


def _check_batch_20_simulation(repo_root: Path, output_dir: Path) -> dict[str, Any]:
    batch_root = output_dir / "batch_20_outputs"
    manifest_path = output_dir / "batch_20_manifest.json"
    manifest_payload = {
        "batch_id": "demo-batch-20",
        "batch_seed": 20261225,
        "workflow_path": str(repo_root / "workflows" / "course_short_v1_api.json"),
        "output_root": str(batch_root),
        "bgm_audio_path": "",
        "topics": [
            _sample_topic_dict(f"demo-topic-{idx + 1:03d}", f"Python 课程演示第 {idx + 1} 讲")
            for idx in range(20)
        ],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False), encoding="utf-8")

    lock = threading.Lock()
    counter = {"n": 0}
    history: dict[str, dict[str, Any]] = {}

    def _comfy_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "0.50.0"}})
        if request.url.path == "/prompt" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            node1 = body["prompt"]["1"]["inputs"]
            task_id = str(node1["task_id"])
            batch_id = str(node1["batch_id"])
            out_root = Path(str(node1["output_root"]))
            topic = json.loads(str(node1["topic_json"]))
            with lock:
                counter["n"] += 1
                prompt_id = f"demo-prompt-{counter['n']:04d}"
            pkg_dir = out_root / batch_id / task_id / "publish_package"
            meta_path = _materialize_mock_package(
                pkg_dir,
                task_id,
                batch_id,
                topic["topic_id"],
                topic["title"],
            )
            history[prompt_id] = {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": {
                    "11": {
                        "package_dir": [str(pkg_dir)],
                        "meta_json_path": [str(meta_path)],
                    }
                },
            }
            return httpx.Response(200, json={"prompt_id": prompt_id, "node_errors": {}})
        if request.url.path.startswith("/history/"):
            pid = request.url.path.rsplit("/", 1)[-1]
            entry = history.get(pid)
            return httpx.Response(200, json={pid: entry} if entry else {})
        return httpx.Response(404, json={})

    settings = _offline_settings()
    cli_stdout = io.StringIO()
    with ComfyUIClient(
        settings,
        transport=httpx.MockTransport(_comfy_handler),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        exit_code = run_cli(
            ["--manifest", str(manifest_path), "--max-concurrency", "4"],
            settings=settings,
            comfyui_client=client,
            stdout=cli_stdout,
        )

    if exit_code != 0:
        raise RuntimeError(f"run_batch CLI returned non-zero exit code: {exit_code}")

    summary_path = batch_root / "demo-batch-20" / "batch_summary.json"
    if not summary_path.is_file():
        raise RuntimeError("batch_summary.json missing after 20-item batch simulation")

    summary: dict[str, Any] = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary["total"] != 20 or summary["succeeded"] != 20 or summary["failed"] != 0:
        raise RuntimeError(f"20-item batch simulation did not reach 20/20: {summary}")
    return summary


def _check_hitl_security_gates(output_dir: Path) -> dict[str, Any]:
    sandbox = output_dir / "hitl_security"
    controller = HITLGateController(storage_path=sandbox / "gates.json")
    controller.create_record("demo-hitl-001", "demo-topic-001")

    # 1. Agent approval blocked (E8001)
    try:
        controller.approve_topic(
            "demo-hitl-001",
            {"actor_role": "agent", "reviewer_id": "agent_bot"},
        )
        raise RuntimeError("Agent topic approval should have failed with E8001")
    except OperatingError as exc:
        if exc.code != ErrorCode.E8001_HITL_APPROVAL_REQUIRED:
            raise

    # 2. Human happy path + auto-publish permanently blocked (E8002)
    human = HumanDecision(actor_role="human", reviewer_id="editor_zhang")
    controller.approve_topic("demo-hitl-001", human)
    controller.mark_rendered_pending_review("demo-hitl-001")
    controller.approve_final_review("demo-hitl-001", human)
    try:
        controller.trigger_auto_publish("demo-hitl-001", platform="douyin")
        raise RuntimeError("Auto-publish should have failed with E8002")
    except OperatingError as exc:
        if exc.code != ErrorCode.E8002_AUTO_PUBLISH_FORBIDDEN:
            raise

    # 3. Empty rejection tags blocked (E8004)
    tracker = RejectionTracker(sandbox / "rejections.jsonl")
    try:
        tracker.record_rejection(
            task_id="demo-hitl-002",
            reviewer_id="editor_zhang",
            tags=[],
            comment="empty tag check",
        )
        raise RuntimeError("Empty rejection tag should have failed with E8004")
    except OperatingError as exc:
        if exc.code != ErrorCode.E8004_REJECTION_TAG_REQUIRED:
            raise

    # 4. Template diff requires human approval (E8003)
    prompts_dir = sandbox / "prompts" / "course_script"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    tpl = prompts_dir / "v1.0.0.j2"
    tpl.write_text("Original line\n", encoding="utf-8")
    manager = TemplateDiffManager(repo_root=sandbox, proposals_dir=sandbox / "proposals")
    proposal = manager.propose_diff(
        target_rel_path="prompts/course_script/v1.0.0.j2",
        proposed_content="Original line\nImproved hook\n",
        rationale="Demo security verification",
        related_rejection_tags=[RejectionReasonTag.PACING_BORING],
    )
    try:
        manager.apply_approved_diff(
            proposal_id=proposal.proposal_id,
            decision={"actor_role": "agent", "reviewer_id": "agent_bot"},
        )
        raise RuntimeError("Agent template diff apply should have failed with E8003")
    except OperatingError as exc:
        if exc.code != ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED:
            raise
    if tpl.read_text(encoding="utf-8") != "Original line\n":
        raise RuntimeError("Template file was mutated despite rejected agent approval")

    # 5. MCP tool whitelist strictly 7 tools with zero forbidden publish/mutate names.
    specs = list_registered_tool_specs(create_mcp_server())
    if len(specs) != 7:
        raise RuntimeError(f"Expected 7 MCP tools, found {len(specs)}")
    for spec in specs:
        lowered = str(spec["name"]).lower()
        for bad in _FORBIDDEN_MCP_PATTERNS:
            if bad in lowered:
                raise RuntimeError(f"Forbidden MCP tool pattern '{bad}' found in '{spec['name']}'")

    return {
        "agent_approval_blocked": "E8001_HITL_APPROVAL_REQUIRED",
        "auto_publish_blocked": "E8002_AUTO_PUBLISH_FORBIDDEN",
        "diff_unapproved_blocked": "E8003_TEMPLATE_DIFF_UNAPPROVED",
        "empty_rejection_blocked": "E8004_REJECTION_TAG_REQUIRED",
        "mcp_tool_count": len(specs),
    }


def _check_secret_scan(repo_root: Path, output_dir: Path) -> dict[str, Any]:
    findings: list[str] = []
    redactor = SecretRedactor()

    # Check git does not track .env when running inside a git worktree.
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "ls-files", ".env", ".env.*"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        for line in proc.stdout.splitlines():
            tracked = line.strip()
            if tracked and tracked != ".env.example":
                findings.append(f"Secret file tracked in git: {tracked}")

    # Check .env.example has empty values only.
    env_example = repo_root / ".env.example"
    if not env_example.is_file():
        findings.append("Missing .env.example")
    else:
        for idx, raw_line in enumerate(env_example.read_text(encoding="utf-8").splitlines(), 1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line or line.split("=", 1)[1].strip() != "":
                findings.append(f".env.example:{idx} must contain empty value only")

    files_to_scan: list[tuple[Path, Path]] = []
    if (repo_root / ".git").exists():
        tracked_proc = subprocess.run(
            ["git", "ls-files"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        for line in tracked_proc.stdout.splitlines():
            rel_str = line.strip()
            if not rel_str:
                continue
            candidate = repo_root / rel_str
            if candidate.is_file():
                files_to_scan.append((candidate, Path(rel_str)))
    else:
        for file_path in sorted(repo_root.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(repo_root)
            if any(part in _SKIP_SCAN_DIRS or part.startswith(".") for part in rel.parts[:-1]):
                continue
            if rel.name == ".env" or (rel.name.startswith(".env.") and rel.name != ".env.example"):
                continue
            files_to_scan.append((file_path, rel))

    if output_dir.exists():
        for file_path in sorted(output_dir.rglob("*")):
            if file_path.is_file():
                files_to_scan.append((file_path, file_path.relative_to(output_dir)))

    scanned_files = 0
    for file_path, rel in files_to_scan:
        if rel.name == ".env" or (rel.name.startswith(".env.") and rel.name != ".env.example"):
            continue
        raw = file_path.read_bytes()
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        scanned_files += 1
        if redactor.contains_secret(text) or _HARDCODED_ENV_RE.search(text):
            findings.append(f"Potential secret detected in {file_path}")
        if rel.name.endswith("_api.json"):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for node_id, node_def in parsed.items():
                    inputs = node_def.get("inputs", {}) if isinstance(node_def, dict) else {}
                    if isinstance(inputs, dict):
                        for inp_key in inputs:
                            if str(inp_key).lower() in FORBIDDEN_WORKFLOW_SECRET_KEYS:
                                findings.append(
                                    f"Forbidden secret input '{inp_key}' in {rel} node {node_id}"
                                )

    if findings:
        raise RuntimeError(f"Secret scan failed with {len(findings)} finding(s): {findings[:5]}")
    return {"scanned_files": scanned_files, "findings": 0}


def _resolve_git_commit(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return "archive-snapshot"
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "unknown"


def run_demo_acceptance(*, repo_root: Path, output_dir: Path) -> dict[str, Any]:
    """Execute all 6 end-to-end offline acceptance checks and write report JSON."""
    output_dir.mkdir(parents=True, exist_ok=True)
    checks: dict[str, str] = {}
    details: dict[str, Any] = {}
    batch_20_summary: dict[str, Any] = {}

    check_runners: list[tuple[str, Any]] = [
        ("repro_locks_check", lambda: verify_repro_locks(repo_root)),
        ("workflow_validation", lambda: _check_workflow_validation(repo_root)),
        ("single_package_smoke", lambda: _check_single_package_smoke(repo_root, output_dir)),
        ("batch_20_simulation", lambda: _check_batch_20_simulation(repo_root, output_dir)),
        ("hitl_security_gates", lambda: _check_hitl_security_gates(output_dir)),
        ("secret_scan", lambda: _check_secret_scan(repo_root, output_dir)),
    ]

    for name, fn in check_runners:
        try:
            res = fn()
            checks[name] = "PASS"
            details[name] = redact_value(res)
            if name == "batch_20_simulation":
                batch_20_summary = redact_value(res)
        except Exception as exc:  # noqa: BLE001
            checks[name] = "FAIL"
            details[name] = {"error": redact_value(str(exc))}

    overall_status = "PASS" if all(status == "PASS" for status in checks.values()) else "FAIL"
    report = redact_value(
        {
            "timestamp": datetime.now(tz=UTC).isoformat().replace("+00:00", "Z"),
            "git_commit": _resolve_git_commit(repo_root),
            "overall_status": overall_status,
            "checks": checks,
            "batch_20_summary": batch_20_summary,
            "details": details,
        }
    )

    report_path = output_dir / "demo_acceptance_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for end-to-end offline Demo acceptance verification."""
    parser = argparse.ArgumentParser(
        description="Run Operating end-to-end offline Demo acceptance verification."
    )
    parser.add_argument(
        "--output-dir",
        default="tmp/demo_accept",
        help="Output directory for demo artifacts and demo_acceptance_report.json.",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root directory.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    out_dir = Path(args.output_dir)
    if not out_dir.is_absolute():
        out_dir = (repo_root / out_dir).resolve()

    report = run_demo_acceptance(repo_root=repo_root, output_dir=out_dir)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0 if report["overall_status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
