"""Offline behavior and zero-secret tests for all 7 Operating MCP tools."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fixtures.mock_clients import (
    build_dummy_settings,
    build_sample_approved_topic_dict,
    create_feishu_mock_transport,
)
from tests.unit.batch.test_planner_and_runner import (
    _build_manifest_payload,
    _create_mock_comfyui_transport,
)

from operating.batch.planner import BatchPlanner
from operating.batch.runner import BatchRunner
from operating.clients.base import RetryPolicy
from operating.clients.comfyui import ComfyUIClient
from operating.clients.feishu import FeishuClient
from operating.config.errors import ErrorCode, OperatingError
from operating.core.hitl import (
    HITLGateController,
    HumanDecision,
    RejectionTracker,
    TemplateDiffManager,
)
from operating.core.schemas import RejectionReasonTag
from operating.mcp.server import create_mcp_server
from operating.mcp.tools_eval import handle_evaluate_batch
from operating.mcp.tools_hitl import (
    handle_apply_approved_diff,
    handle_propose_template_diff,
    handle_record_human_review,
)
from operating.mcp.tools_preflight import handle_preflight_check
from operating.mcp.tools_schedule import (
    handle_dispatch_batch,
    handle_sync_approved_topics,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPO_ROOT / "workflows" / "course_short_v1_api.json"


def test_mcp_preflight_check_reports_booleans_and_zero_plaintext_secrets() -> None:
    settings = build_dummy_settings()
    with ComfyUIClient(
        settings,
        transport=httpx.MockTransport(
            lambda req: (
                httpx.Response(200, json={"system": {"comfyui_version": "0.3.10"}})
                if req.url.path == "/system_stats"
                else httpx.Response(404, json={})
            )
        ),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as comfyui:
        result = handle_preflight_check(
            workflow_path=str(WORKFLOW_PATH),
            topic_json=json.dumps(build_sample_approved_topic_dict(), ensure_ascii=False),
            settings=settings,
            comfyui_client=comfyui,
        )

    assert result["env_configured"]["ARK_API_KEY"] is True
    assert result["env_configured"]["FEISHU_APP_SECRET"] is True
    assert result["workflow_validation"]["passed"] is True
    assert result["workflow_validation"]["validation_source"] == "static_fallback"
    assert result["comfyui_health"]["reachable"] is True
    assert result["topic_preflight"]["approved"] is True

    serialized = json.dumps(result, ensure_ascii=False)
    for secret in settings.all_secret_values():
        assert secret not in serialized


def test_mcp_preflight_check_strictly_validates_against_live_object_info() -> None:
    """When ComfyUI /object_info succeeds, missing CS* nodes MUST fail preflight (no masking)."""
    settings = build_dummy_settings()

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "0.50.0"}})
        if req.url.path == "/object_info":
            return httpx.Response(
                200,
                json={
                    "KSampler": {
                        "input": {"required": {}},
                        "output": ["LATENT"],
                    }
                },
            )
        return httpx.Response(404, json={})

    with ComfyUIClient(
        settings,
        transport=httpx.MockTransport(_handler),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as comfyui:
        result = handle_preflight_check(
            workflow_path=str(WORKFLOW_PATH),
            settings=settings,
            comfyui_client=comfyui,
        )

    assert result["comfyui_health"]["reachable"] is True
    assert result["workflow_validation"]["passed"] is False
    assert result["workflow_validation"]["validation_source"] == "live_comfyui"
    assert (
        result["workflow_validation"]["error"]["code"] == ErrorCode.E6002_NODE_NOT_REGISTERED.value
    )


def test_mcp_sync_approved_topics_and_dispatch_batch_dry_run_default(tmp_path: Path) -> None:
    settings = build_dummy_settings()
    manifest_path = tmp_path / "synced_manifest.json"

    feishu = FeishuClient(
        settings,
        transport=create_feishu_mock_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    )
    try:
        sync_result = handle_sync_approved_topics(
            batch_id="mcp-batch-001",
            output_manifest_path=str(manifest_path),
            limit=20,
            batch_seed=20261225,
            settings=settings,
            feishu_client=feishu,
            workflow_path=str(WORKFLOW_PATH),
            output_root=str(tmp_path / "outputs"),
            allowed_output_root=tmp_path,
        )

        # Path traversal escaping allowed_output_root must be rejected with E2002.
        with pytest.raises(OperatingError) as exc_escape:
            handle_sync_approved_topics(
                batch_id="mcp-batch-escape",
                output_manifest_path=str(tmp_path.parent / "escaped_manifest.json"),
                settings=settings,
                feishu_client=feishu,
                allowed_output_root=tmp_path,
            )
        assert exc_escape.value.code == ErrorCode.E2002_SCHEMA_INVALID
    finally:
        feishu.close()

    assert manifest_path.is_file()
    assert sync_result["approved_count"] == 2
    assert sync_result["topic_ids"] == ["topic-001", "topic-002"]

    # Default dry_run=True submits 0 prompts to ComfyUI.
    recorded_prompts: list[dict[str, Any]] = []
    with ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(recorded_prompts=recorded_prompts),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as comfyui:
        dry_result = handle_dispatch_batch(
            manifest_path=str(manifest_path),
            settings=settings,
            comfyui_client=comfyui,
        )
        assert dry_result["dry_run"] is True
        assert dry_result["total_items"] == 2
        assert len(recorded_prompts) == 0

        # Explicit dry_run=False dispatches strictly via ComfyUI HTTP API.
        run_result = handle_dispatch_batch(
            manifest_path=str(manifest_path),
            dry_run=False,
            max_concurrency=2,
            settings=settings,
            comfyui_client=comfyui,
        )
        assert run_result["dry_run"] is False
        assert run_result["succeeded"] == 2
        assert run_result["failed"] == 0
        assert len(recorded_prompts) == 2


def test_mcp_evaluate_batch_aggregates_meta_cost_qc_and_rejections(tmp_path: Path) -> None:
    manifest_data = _build_manifest_payload(
        count=3,
        output_root=tmp_path,
        batch_id="eval-batch-001",
    )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")

    settings = build_dummy_settings()
    planner = BatchPlanner(settings)
    plan, template_wf = planner.build_plan_from_file(manifest_path)

    with ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as comfyui:
        BatchRunner(comfyui, settings=settings, poll_interval_sec=0.0).run(
            plan,
            template_wf,
            max_concurrency=2,
        )

    rej_log = tmp_path / "hitl" / "rejections.jsonl"
    tracker = RejectionTracker(rej_log)
    tracker.record_rejection(
        task_id=plan.items[0].task_id,
        reviewer_id="editor_zhang",
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="Timing off slightly",
    )

    report = handle_evaluate_batch(
        batch_dir=str(tmp_path / "eval-batch-001"),
        rejection_log_path=str(rej_log),
    )
    assert report["batch_id"] == "eval-batch-001"
    assert report["meta_records_found"] == 3
    assert report["qc_passed_count"] == 3
    assert report["qc_pass_rate"] == 1.0
    assert report["total_cost_cny"] == pytest.approx(4.5, rel=1e-4)
    assert report["rejection_analytics"]["total_rejections"] == 1
    assert report["rejection_analytics"]["tag_counts"]["SUBTITLE_SYNC"] == 1


def test_mcp_hitl_review_and_template_diff_tools_enforce_human_gates(tmp_path: Path) -> None:
    settings = build_dummy_settings()
    gate_store = tmp_path / "hitl" / "gates.json"
    rej_log = tmp_path / "hitl" / "rejections.jsonl"
    human = HumanDecision(actor_role="human", reviewer_id="editor_zhang")

    # Task without Gate 1 approval / rendered state MUST NOT skip Gate 1 via MCP (E8001).
    with pytest.raises(OperatingError) as exc_gate1_skip:
        handle_record_human_review(
            task_id="task-unapproved-skip",
            reviewer_id="editor_zhang",
            actor_role="human",
            decision="approved_for_publish",
            gate_store_path=gate_store,
            rejection_log_path=rej_log,
            outputs_root=tmp_path / "outputs",
        )
    assert exc_gate1_skip.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED

    # Advance task-001 and task-002 legitimately through Gate 1 -> rendered_pending_review.
    controller = HITLGateController(storage_path=gate_store)
    for tid, topic_id in (("task-001", "topic-001"), ("task-002", "topic-002")):
        controller.create_record(task_id=tid, topic_id=topic_id)
        controller.approve_topic(tid, human)
        controller.mark_rendered_pending_review(tid)

    # Agent blocked from recording final review (E8001).
    with pytest.raises(OperatingError) as exc_agent:
        handle_record_human_review(
            task_id="task-001",
            reviewer_id="antigravity_agent",
            actor_role="agent",
            decision="approved_for_publish",
            gate_store_path=gate_store,
            rejection_log_path=rej_log,
            outputs_root=tmp_path / "outputs",
        )
    assert exc_agent.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED

    # Human rejection without tags blocked (E8004).
    with pytest.raises(OperatingError) as exc_missing_tag:
        handle_record_human_review(
            task_id="task-001",
            reviewer_id="editor_zhang",
            actor_role="human",
            decision="rejected",
            rejection_tags=[],
            comment="Missing tag",
            gate_store_path=gate_store,
            rejection_log_path=rej_log,
            outputs_root=tmp_path / "outputs",
        )
    assert exc_missing_tag.value.code == ErrorCode.E8004_REJECTION_TAG_REQUIRED

    # Human rejection with valid tag + Feishu sync succeeds cleanly.
    feishu = FeishuClient(
        settings,
        transport=create_feishu_mock_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    )
    try:
        rej_res = handle_record_human_review(
            task_id="task-001",
            reviewer_id="editor_zhang",
            actor_role="human",
            decision="rejected",
            rejection_tags=["PACING_BORING"],
            comment="Tighten opening 3 seconds",
            feishu_record_id="rec_rev_001",
            settings=settings,
            feishu_client=feishu,
            gate_store_path=gate_store,
            rejection_log_path=rej_log,
            outputs_root=tmp_path / "outputs",
        )
    finally:
        feishu.close()
    assert rej_res["state"] == "rejected"
    assert rej_res["feishu_synced"] is True
    assert rej_res["rejection_tags"] == ["PACING_BORING"]

    # Auto-publish decision is permanently forbidden (E8002).
    with pytest.raises(OperatingError) as exc_auto_pub:
        handle_record_human_review(
            task_id="task-002",
            reviewer_id="editor_zhang",
            actor_role="human",
            decision="auto_publish",
            gate_store_path=gate_store,
            rejection_log_path=rej_log,
            outputs_root=tmp_path / "outputs",
        )
    assert exc_auto_pub.value.code == ErrorCode.E8002_AUTO_PUBLISH_FORBIDDEN

    # Human approval for publish transitions to final_approved.
    approve_res = handle_record_human_review(
        task_id="task-002",
        reviewer_id="editor_zhang",
        actor_role="human",
        decision="approved_for_publish",
        comment="Looks good",
        gate_store_path=gate_store,
        rejection_log_path=rej_log,
        outputs_root=tmp_path / "outputs",
    )
    assert approve_res["state"] == "final_approved"

    # Template diff propose + agent block + self-attested human block + out-of-band receipt apply.
    prompts_dir = tmp_path / "prompts" / "course_script"
    prompts_dir.mkdir(parents=True)
    tpl = prompts_dir / "v1.0.0.j2"
    tpl.write_text("Line A\n", encoding="utf-8")
    proposals_dir = tmp_path / "proposals"

    proposed = handle_propose_template_diff(
        target_rel_path="prompts/course_script/v1.0.0.j2",
        proposed_content="Line A\nLine B\n",
        rationale="Add concrete hook rule",
        related_rejection_tags=["PACING_BORING"],
        repo_root=tmp_path,
        proposals_dir=proposals_dir,
    )
    assert proposed["status"] == "pending_human_approval"
    assert tpl.read_text(encoding="utf-8") == "Line A\n"

    with pytest.raises(OperatingError) as exc_diff_agent:
        handle_apply_approved_diff(
            proposal_id=proposed["proposal_id"],
            reviewer_id="antigravity_agent",
            actor_role="agent",
            repo_root=tmp_path,
            proposals_dir=proposals_dir,
        )
    assert exc_diff_agent.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED
    assert tpl.read_text(encoding="utf-8") == "Line A\n"

    # Self-attested actor_role="human" via MCP WITHOUT out-of-band human receipt MUST fail!
    with pytest.raises(OperatingError) as exc_self_attest:
        handle_apply_approved_diff(
            proposal_id=proposed["proposal_id"],
            reviewer_id="editor_zhang",
            actor_role="human",
            repo_root=tmp_path,
            proposals_dir=proposals_dir,
        )
    assert exc_self_attest.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED
    assert tpl.read_text(encoding="utf-8") == "Line A\n"

    # After out-of-band human approval receipt is recorded, MCP apply succeeds.
    TemplateDiffManager(repo_root=tmp_path, proposals_dir=proposals_dir).approve_proposal(
        proposal_id=proposed["proposal_id"],
        decision=human,
    )
    applied = handle_apply_approved_diff(
        proposal_id=proposed["proposal_id"],
        reviewer_id="editor_zhang",
        actor_role="human",
        repo_root=tmp_path,
        proposals_dir=proposals_dir,
    )
    assert applied["status"] == "approved_and_applied"
    assert tpl.read_text(encoding="utf-8") == "Line A\nLine B\n"


def test_mcp_fastmcp_server_end_to_end_tool_dispatch_offline(tmp_path: Path) -> None:
    settings = build_dummy_settings()
    prompts_dir = tmp_path / "prompts" / "course_script"
    prompts_dir.mkdir(parents=True)
    tpl = prompts_dir / "v1.0.0.j2"
    tpl.write_text("Base prompt\n", encoding="utf-8")

    manifest_path = tmp_path / "mcp_manifest.json"
    proposals_dir = tmp_path / "proposals"
    gate_store = tmp_path / "hitl" / "gates.json"
    rej_log = tmp_path / "hitl" / "rejections.jsonl"

    feishu = FeishuClient(
        settings,
        transport=create_feishu_mock_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    )
    comfyui = ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    )
    try:
        server = create_mcp_server(
            settings=settings,
            comfyui_client=comfyui,
            feishu_client=feishu,
            repo_root=tmp_path,
            proposals_dir=proposals_dir,
            rejection_log_path=rej_log,
            gate_store_path=gate_store,
        )

        # Call each of the 7 registered FastMCP tools through the MCP protocol interface.
        asyncio.run(
            server.call_tool("operating_preflight_check", {"workflow_path": str(WORKFLOW_PATH)})
        )
        asyncio.run(
            server.call_tool(
                "operating_sync_approved_topics",
                {"batch_id": "srv-batch-001", "output_manifest_path": str(manifest_path)},
            )
        )
        # Re-point output_root inside manifest to tmp_path so tests stay isolated.
        synced = json.loads(manifest_path.read_text(encoding="utf-8"))
        synced["output_root"] = str(tmp_path / "outputs")
        synced["workflow_path"] = str(WORKFLOW_PATH)
        manifest_path.write_text(json.dumps(synced, ensure_ascii=False), encoding="utf-8")

        asyncio.run(
            server.call_tool(
                "operating_dispatch_batch",
                {"manifest_path": str(manifest_path), "dry_run": False},
            )
        )
        asyncio.run(
            server.call_tool(
                "operating_evaluate_batch",
                {"batch_dir": str(tmp_path / "outputs" / "srv-batch-001")},
            )
        )
        asyncio.run(
            server.call_tool(
                "operating_record_human_review",
                {
                    "task_id": "task-001-topic-001",
                    "reviewer_id": "editor_zhang",
                    "actor_role": "human",
                    "decision": "approved_for_publish",
                },
            )
        )
        prop_res = asyncio.run(
            server.call_tool(
                "operating_propose_template_diff",
                {
                    "target_rel_path": "prompts/course_script/v1.0.0.j2",
                    "proposed_content": "Base prompt\nRefined CTA\n",
                    "rationale": "Refine CTA wording",
                },
            )
        )
        # Extract proposal_id from FastMCP structured or text response.
        prop_text = str(prop_res)
        proposal_files = list(proposals_dir.glob("prop-*.json"))
        assert len(proposal_files) == 1
        assert "pending_human_approval" in prop_text
        prop_id = proposal_files[0].stem

        # Issue out-of-band human approval receipt before calling MCP apply tool.
        TemplateDiffManager(repo_root=tmp_path, proposals_dir=proposals_dir).approve_proposal(
            proposal_id=prop_id,
            decision=HumanDecision(actor_role="human", reviewer_id="editor_zhang"),
        )

        asyncio.run(
            server.call_tool(
                "operating_apply_approved_diff",
                {
                    "proposal_id": prop_id,
                    "reviewer_id": "editor_zhang",
                    "actor_role": "human",
                },
            )
        )
        assert tpl.read_text(encoding="utf-8") == "Base prompt\nRefined CTA\n"
    finally:
        feishu.close()
        comfyui.close()
