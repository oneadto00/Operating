"""Offline unit tests for BatchPlanner, BatchRunner, failure isolation, and reruns."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fixtures.mock_clients import (
    TINY_MP4_BYTES,
    TINY_PNG_BYTES,
    build_dummy_settings,
    build_sample_approved_topic_dict,
)

from operating.batch.planner import BatchManifest, BatchPlanner
from operating.batch.runner import BatchRunner
from operating.clients.base import RetryPolicy
from operating.clients.comfyui import ComfyUIClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.compliance import REGULATION_TITLE, build_ai_disclosure
from operating.core.cost import build_meta_record, write_meta_json
from operating.core.schemas import (
    ComplianceReport,
    QCCheckItem,
    QCReport,
    StepExecutionMetric,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPO_ROOT / "workflows" / "course_short_v1_api.json"


def _write_valid_publish_package(
    *,
    package_dir: Path,
    task_id: str,
    batch_id: str,
    topic_id: str,
    topic_title: str,
    cost_cny: float = 1.5,
) -> Path:
    """Materialize a minimal valid publish package passing validate_publish_package."""
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "video.mp4").write_bytes(TINY_MP4_BYTES)
    (package_dir / "cover.png").write_bytes(TINY_PNG_BYTES)
    (package_dir / "subtitles.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname\n"
        "Style: AIDisclosure,Noto Sans CJK SC\n\n"
        "[Events]\n"
        "Dialogue: 0,0:00:00.00,0:00:45.00,AIDisclosure,,0,0,0,,AI生成合成内容\n",
        encoding="utf-8",
    )
    disclosure = build_ai_disclosure(generated_at=datetime(2026, 12, 25, 10, 0, tzinfo=UTC))
    (package_dir / "copy.txt").write_text(
        f"标题：{topic_title}\n合规声明（{REGULATION_TITLE}）：{disclosure.caption_notice}\n",
        encoding="utf-8",
    )
    steps = [
        StepExecutionMetric(
            stage=PipelineStage.TOPIC_LOAD,
            model_id="local-topic-v1",
            seed=0,
            duration_ms=10,
            retries=0,
            cost_cny=0.0,
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.SCRIPT_GEN,
            model_id="doubao-pro-32k-241215",
            seed=101,
            duration_ms=120,
            retries=0,
            cost_cny=round(cost_cny * 0.2, 6),
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.TTS_AUDIO,
            model_id="doubao-tts-v1-202501",
            seed=102,
            duration_ms=90,
            retries=0,
            cost_cny=round(cost_cny * 0.3, 6),
            status="ok",
        ),
        StepExecutionMetric(
            stage=PipelineStage.VISUAL_GEN,
            model_id="doubao-seedance-1-0-pro-250528",
            seed=103,
            duration_ms=250,
            retries=0,
            cost_cny=round(cost_cny * 0.5, 6),
            status="ok",
        ),
    ]
    compliance = ComplianceReport(passed=True, violations=[], disclosure=disclosure)
    qc = QCReport(
        passed=True,
        checks=[
            QCCheckItem(
                dimension="duration",
                passed=True,
                measured=45.0,
                threshold="15.0..180.0",
            )
        ],
    )
    meta = build_meta_record(
        task_id=task_id,
        batch_id=batch_id,
        topic_id=topic_id,
        topic_title=topic_title,
        template_version="v1.0.0",
        prompt_version="1.0.0",
        prompt_sha256="a" * 64,
        steps=steps,
        compliance_result=compliance,
        qc_result=qc,
        ai_disclosure=disclosure,
    )
    meta_path = package_dir / "meta.json"
    write_meta_json(meta, meta_path)
    return meta_path


def _build_manifest_payload(
    *,
    count: int,
    output_root: Path,
    batch_id: str = "batch-20261225",
    batch_seed: int = 20261225,
) -> dict[str, Any]:
    topics = [
        build_sample_approved_topic_dict(
            topic_id=f"topic-{idx + 1:03d}",
            title=f"Python 课程知识点第 {idx + 1} 讲",
        )
        for idx in range(count)
    ]
    return {
        "batch_id": batch_id,
        "batch_seed": batch_seed,
        "workflow_path": str(WORKFLOW_PATH),
        "output_root": str(output_root),
        "bgm_audio_path": "",
        "topics": topics,
    }


def _create_mock_comfyui_transport(
    *,
    fail_task_ids_once: set[str] | None = None,
    recorded_prompts: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    lock = threading.Lock()
    counter = {"n": 0}
    history_store: dict[str, dict[str, Any]] = {}
    remaining_failures = set(fail_task_ids_once or set())

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "0.3.10"}})

        if request.url.path == "/prompt" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            workflow = body["prompt"]
            node1 = workflow["1"]["inputs"]
            task_id = str(node1["task_id"])
            batch_id = str(node1["batch_id"])
            output_root = Path(str(node1["output_root"]))
            topic = json.loads(str(node1["topic_json"]))

            with lock:
                counter["n"] += 1
                prompt_id = f"prompt-{counter['n']:04d}"
                if recorded_prompts is not None:
                    recorded_prompts.append(
                        {
                            "prompt_id": prompt_id,
                            "task_id": task_id,
                            "workflow": workflow,
                        }
                    )
                should_fail = task_id in remaining_failures
                if should_fail:
                    remaining_failures.remove(task_id)

            if should_fail:
                history_store[prompt_id] = {
                    "status": {
                        "status_str": "error",
                        "completed": True,
                        "messages": [
                            [
                                "execution_error",
                                {
                                    "prompt_id": prompt_id,
                                    "node_id": "4",
                                    "node_type": "CSDoubaoTTS",
                                    "exception_message": (
                                        "[E3001_CLIENT_TIMEOUT][04_tts_audio] Simulated TTS timeout"
                                    ),
                                },
                            ]
                        ],
                    },
                    "outputs": {},
                }
            else:
                pkg_dir = output_root / batch_id / task_id / "publish_package"
                meta_path = _write_valid_publish_package(
                    package_dir=pkg_dir,
                    task_id=task_id,
                    batch_id=batch_id,
                    topic_id=topic["topic_id"],
                    topic_title=topic["title"],
                )
                history_store[prompt_id] = {
                    "status": {
                        "status_str": "success",
                        "completed": True,
                        "messages": [["execution_success", {"prompt_id": prompt_id}]],
                    },
                    "outputs": {
                        "11": {
                            "package_dir": [str(pkg_dir)],
                            "meta_json_path": [str(meta_path)],
                        }
                    },
                }

            return httpx.Response(200, json={"prompt_id": prompt_id, "node_errors": {}})

        if request.url.path.startswith("/history/"):
            prompt_id = request.url.path.rsplit("/", 1)[-1]
            entry = history_store.get(prompt_id)
            if entry is None:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={prompt_id: entry})

        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(_handler)


@pytest.mark.parametrize("batch_size", [20, 50])
def test_batch_runner_completes_20_and_50_item_batches_offline(
    tmp_path: Path,
    batch_size: int,
) -> None:
    started = time.monotonic()
    manifest_data = _build_manifest_payload(
        count=batch_size,
        output_root=tmp_path,
        batch_id=f"batch-{batch_size}",
    )
    manifest_path = tmp_path / f"manifest_{batch_size}.json"
    manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")

    settings = build_dummy_settings(operating_daily_budget_cny=500.0)
    planner = BatchPlanner(settings)
    plan, template_wf = planner.build_plan_from_file(manifest_path)

    assert len(plan.items) == batch_size
    assert plan.workflow_report.passed is True
    assert len({item.base_seed for item in plan.items}) == batch_size

    recorded_prompts: list[dict[str, Any]] = []
    transport = _create_mock_comfyui_transport(recorded_prompts=recorded_prompts)
    with ComfyUIClient(
        settings,
        transport=transport,
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        runner = BatchRunner(client, settings=settings, poll_interval_sec=0.0)
        state, summary = runner.run(plan, template_wf, max_concurrency=4)

    elapsed = time.monotonic() - started
    assert elapsed < 5.0
    assert len(recorded_prompts) == batch_size
    assert summary.total == batch_size
    assert summary.succeeded == batch_size
    assert summary.failed == 0
    assert summary.pass_rate == 1.0
    assert summary.total_cost_cny == pytest.approx(batch_size * 1.5, rel=1e-4)
    assert summary.per_stage_avg_ms["02_script_gen"] == pytest.approx(120.0)
    assert len(state.items) == batch_size

    summary_path = tmp_path / f"batch-{batch_size}" / "batch_summary.json"
    state_path = tmp_path / f"batch-{batch_size}" / "batch_state.json"
    assert summary_path.is_file()
    assert state_path.is_file()


def test_planner_rejects_over_50_topics_and_unapproved_topics(tmp_path: Path) -> None:
    settings = build_dummy_settings()
    planner = BatchPlanner(settings)

    # 51 topics violates the 50-item cap -> E7001
    over_50 = _build_manifest_payload(count=51, output_root=tmp_path)
    over_50_path = tmp_path / "over_50.json"
    over_50_path.write_text(json.dumps(over_50, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(OperatingError) as exc_over:
        planner.build_plan_from_file(over_50_path)
    assert exc_over.value.code == ErrorCode.E7001_BATCH_MANIFEST_INVALID

    # Unapproved topic -> E2001
    unapproved = _build_manifest_payload(count=2, output_root=tmp_path)
    unapproved["topics"][1]["approval_status"] = "draft"
    unapproved_path = tmp_path / "unapproved.json"
    unapproved_path.write_text(json.dumps(unapproved, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(OperatingError) as exc_unapproved:
        planner.build_plan_from_file(unapproved_path)
    assert exc_unapproved.value.code == ErrorCode.E2001_TOPIC_UNAPPROVED


def test_planner_blocks_over_budget_before_any_prompt_submission(tmp_path: Path) -> None:
    manifest_data = _build_manifest_payload(count=20, output_root=tmp_path)
    manifest = BatchManifest.model_validate(manifest_data)
    settings = build_dummy_settings(operating_daily_budget_cny=10.0)
    planner = BatchPlanner(settings)

    with pytest.raises(OperatingError) as exc_info:
        planner.build_plan(manifest)
    assert exc_info.value.code == ErrorCode.E7003_BUDGET_EXCEEDED

    # Explicit override allows planning when operator passes --allow-over-budget.
    plan, _ = planner.build_plan(manifest, allow_over_budget=True)
    assert plan.over_budget is True
    assert plan.estimated_total_cost_cny > 10.0


def test_runner_failure_isolation_rerun_failed_and_resume(tmp_path: Path) -> None:
    manifest_data = _build_manifest_payload(count=5, output_root=tmp_path, batch_id="batch-rerun")
    manifest_path = tmp_path / "manifest_5.json"
    manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")

    settings = build_dummy_settings()
    planner = BatchPlanner(settings)
    plan, template_wf = planner.build_plan_from_file(manifest_path)
    third_task_id = plan.items[2].task_id

    recorded_prompts: list[dict[str, Any]] = []
    transport = _create_mock_comfyui_transport(
        fail_task_ids_once={third_task_id},
        recorded_prompts=recorded_prompts,
    )

    with ComfyUIClient(
        settings,
        transport=transport,
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        runner = BatchRunner(client, settings=settings, poll_interval_sec=0.0)

        # First pass: 4 succeed, 3rd item fails at stage 04_tts_audio.
        state_1, summary_1 = runner.run(plan, template_wf, max_concurrency=2)
        assert len(recorded_prompts) == 5
        assert summary_1.succeeded == 4
        assert summary_1.failed == 1
        assert summary_1.failed_by_stage == {"04_tts_audio": 1}
        failed_item = state_1.items[third_task_id]
        assert failed_item.status == "failed"
        assert failed_item.failed_stage == PipelineStage.TTS_AUDIO
        assert failed_item.error_code == ErrorCode.E6004_NODE_EXEC_FAILED
        assert failed_item.attempts == 1

        # Second pass with --rerun-failed: ONLY the failed 3rd item is submitted (1 prompt).
        recorded_prompts.clear()
        state_2, summary_2 = runner.run(plan, template_wf, max_concurrency=2, rerun_failed=True)
        assert len(recorded_prompts) == 1
        assert recorded_prompts[0]["task_id"] == third_task_id
        assert summary_2.succeeded == 5
        assert summary_2.failed == 0
        assert summary_2.skipped_resumed == 4
        assert state_2.items[third_task_id].attempts == 2
        assert state_2.items[third_task_id].status == "succeeded"

        # Third pass with --resume: all 5 already valid packages are skipped (0 prompts).
        recorded_prompts.clear()
        _, summary_3 = runner.run(plan, template_wf, max_concurrency=2, resume=True)
        assert len(recorded_prompts) == 0
        assert summary_3.succeeded == 5
        assert summary_3.skipped_resumed == 5


def test_runner_single_task_id_and_invalid_task_id(tmp_path: Path) -> None:
    manifest_data = _build_manifest_payload(count=3, output_root=tmp_path, batch_id="batch-single")
    manifest = BatchManifest.model_validate(manifest_data)
    settings = build_dummy_settings()
    planner = BatchPlanner(settings)
    plan, template_wf = planner.build_plan(manifest)

    recorded_prompts: list[dict[str, Any]] = []
    transport = _create_mock_comfyui_transport(recorded_prompts=recorded_prompts)
    with ComfyUIClient(
        settings,
        transport=transport,
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        runner = BatchRunner(client, settings=settings, poll_interval_sec=0.0)

        with pytest.raises(OperatingError) as exc_info:
            runner.run(plan, template_wf, task_id="nonexistent-task")
        assert exc_info.value.code == ErrorCode.E7002_STAGE_RERUN_INVALID

        target_id = plan.items[1].task_id
        _, summary = runner.run(plan, template_wf, task_id=target_id)
        assert len(recorded_prompts) == 1
        assert recorded_prompts[0]["task_id"] == target_id
        assert summary.succeeded == 1
