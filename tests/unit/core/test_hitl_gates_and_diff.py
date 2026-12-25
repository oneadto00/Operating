"""Offline unit tests for HITL 3-gate state machine, rejection tracker, and template diff flow."""

from __future__ import annotations

from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError
from operating.core.hitl import (
    ContentLifecycleState,
    HITLGateController,
    HumanDecision,
    RejectionTracker,
    TemplateDiffManager,
)
from operating.core.schemas import RejectionReasonTag


def test_hitl_gate_lifecycle_human_happy_path_and_agent_blocks(tmp_path: Path) -> None:
    store_path = tmp_path / "hitl" / "gates.json"
    controller = HITLGateController(storage_path=store_path)
    rec = controller.create_record(task_id="task-001", topic_id="topic-001")
    assert rec.state == ContentLifecycleState.DRAFT_TOPIC

    # Agent attempting topic approval must be rejected with E8001, leaving state unchanged.
    with pytest.raises(OperatingError) as exc_agent_topic:
        controller.approve_topic(
            "task-001",
            {"actor_role": "agent", "reviewer_id": "antigravity_bot"},
        )
    assert exc_agent_topic.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED
    assert controller.get_record("task-001").state == ContentLifecycleState.DRAFT_TOPIC

    # Rendering before topic approval is forbidden.
    with pytest.raises(OperatingError) as exc_render_early:
        controller.mark_rendered_pending_review("task-001")
    assert exc_render_early.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED

    # Human approves topic -> topic_approved.
    human = HumanDecision(actor_role="human", reviewer_id="editor_zhang", note="Approved topic")
    rec = controller.approve_topic("task-001", human)
    assert rec.state == ContentLifecycleState.TOPIC_APPROVED

    # System marks ComfyUI render finished -> rendered_pending_review.
    rec = controller.mark_rendered_pending_review("task-001")
    assert rec.state == ContentLifecycleState.RENDERED_PENDING_REVIEW

    # Agent attempting final review approval must be blocked with E8001.
    with pytest.raises(OperatingError) as exc_agent_final:
        controller.approve_final_review(
            "task-001",
            {"actor_role": "agent", "reviewer_id": "antigravity_bot"},
        )
    assert exc_agent_final.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED
    assert controller.get_record("task-001").state == ContentLifecycleState.RENDERED_PENDING_REVIEW

    # Human approves final cut -> final_approved.
    rec = controller.approve_final_review("task-001", human)
    assert rec.state == ContentLifecycleState.FINAL_APPROVED

    # Any auto-publish attempt is permanently forbidden with E8002.
    with pytest.raises(OperatingError) as exc_auto_pub:
        controller.trigger_auto_publish("task-001", platform="douyin")
    assert exc_auto_pub.value.code == ErrorCode.E8002_AUTO_PUBLISH_FORBIDDEN
    assert controller.get_record("task-001").state == ContentLifecycleState.FINAL_APPROVED

    # Agent cannot even record manual publish.
    with pytest.raises(OperatingError) as exc_agent_pub:
        controller.record_manual_publish(
            "task-001",
            {"actor_role": "agent", "reviewer_id": "antigravity_bot"},
        )
    assert exc_agent_pub.value.code == ErrorCode.E8001_HITL_APPROVAL_REQUIRED

    # Human manually publishes and records completion -> manually_published_recorded.
    rec = controller.record_manual_publish("task-001", human, platform="douyin")
    assert rec.state == ContentLifecycleState.MANUALLY_PUBLISHED_RECORDED
    assert len(rec.history) == 4

    # Persistence survives controller reload.
    reloaded = HITLGateController(storage_path=store_path)
    reloaded_state = reloaded.get_record("task-001").state
    assert reloaded_state == ContentLifecycleState.MANUALLY_PUBLISHED_RECORDED


def test_hitl_gate_rejection_requires_tags_and_rejection_tracker_summarizes(tmp_path: Path) -> None:
    controller = HITLGateController()
    controller.create_record(task_id="task-rej", topic_id="topic-002")
    human = HumanDecision(actor_role="human", reviewer_id="editor_li")
    controller.approve_topic("task-rej", human)
    controller.mark_rendered_pending_review("task-rej")

    # Empty rejection tags raise E8004 and keep state unchanged.
    with pytest.raises(OperatingError) as exc_empty:
        controller.reject_final_review("task-rej", human, tags=[], comment="Needs rework")
    assert exc_empty.value.code == ErrorCode.E8004_REJECTION_TAG_REQUIRED
    assert controller.get_record("task-rej").state == ContentLifecycleState.RENDERED_PENDING_REVIEW

    # Valid rejection transitions to rejected and returns RejectionRecord.
    rec, rej_record = controller.reject_final_review(
        "task-rej",
        human,
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="Subtitle drifts at 20s",
    )
    assert rec.state == ContentLifecycleState.REJECTED
    assert rej_record.tags == [RejectionReasonTag.SUBTITLE_SYNC]

    # RejectionTracker enforces non-empty tags and computes frequency + ratios.
    tracker = RejectionTracker(tmp_path / "hitl" / "rejections.jsonl")
    with pytest.raises(OperatingError) as exc_tracker_empty:
        tracker.record_rejection(
            task_id="task-0",
            reviewer_id="editor_li",
            tags=[],
            comment="No tag supplied",
        )
    assert exc_tracker_empty.value.code == ErrorCode.E8004_REJECTION_TAG_REQUIRED

    tracker.record_rejection(
        task_id="task-1",
        reviewer_id="editor_li",
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="Drift on scene 2",
        template_version="v1.0.0",
    )
    tracker.record_rejection(
        task_id="task-2",
        reviewer_id="editor_li",
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="Late caption start",
        template_version="v1.0.0",
    )
    tracker.record_rejection(
        task_id="task-3",
        reviewer_id="editor_zhang",
        tags=[RejectionReasonTag.PACING_BORING],
        comment="Hook is too slow",
        template_version="v1.1.0",
    )

    analytics = tracker.summarize()
    assert analytics.total_rejections == 3
    assert analytics.tag_counts[RejectionReasonTag.SUBTITLE_SYNC] == 2
    assert analytics.tag_counts[RejectionReasonTag.PACING_BORING] == 1
    assert analytics.tag_ratios[RejectionReasonTag.SUBTITLE_SYNC] == pytest.approx(2 / 3, rel=1e-3)
    assert analytics.tag_ratios[RejectionReasonTag.PACING_BORING] == pytest.approx(1 / 3, rel=1e-3)
    assert analytics.top_tags[0] == RejectionReasonTag.SUBTITLE_SYNC
    assert analytics.by_template_version == {"v1.0.0": 2, "v1.1.0": 1}


def test_template_diff_manager_path_guard_approval_lock_and_sha_conflict(tmp_path: Path) -> None:
    prompts_dir = tmp_path / "prompts" / "course_script"
    prompts_dir.mkdir(parents=True)
    template_file = prompts_dir / "v1.0.0.j2"
    original_text = "Title: {{ topic_title }}\nKeep hook crisp.\n"
    template_file.write_text(original_text, encoding="utf-8")

    # Outside file for path traversal negative check.
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("do not touch\n", encoding="utf-8")

    manager = TemplateDiffManager(repo_root=tmp_path, proposals_dir=tmp_path / "proposals")

    # Path traversal outside prompts/ must raise E2002.
    with pytest.raises(OperatingError) as exc_traversal:
        manager.propose_diff(
            target_rel_path="prompts/../outside.txt",
            proposed_content="hacked\n",
            rationale="Attempt traversal",
        )
    assert exc_traversal.value.code == ErrorCode.E2002_SCHEMA_INVALID

    with pytest.raises(OperatingError) as exc_non_prompts:
        manager.propose_diff(
            target_rel_path="outside.txt",
            proposed_content="hacked\n",
            rationale="Attempt outside prompts",
        )
    assert exc_non_prompts.value.code == ErrorCode.E2002_SCHEMA_INVALID

    # Proposing diff keeps original template bytes untouched.
    proposed_text = "Title: {{ topic_title }}\nOpen with a 3-second concrete question.\n"
    proposal = manager.propose_diff(
        target_rel_path="prompts/course_script/v1.0.0.j2",
        proposed_content=proposed_text,
        rationale="Improve hook pacing based on PACING_BORING feedback",
        related_rejection_tags=[RejectionReasonTag.PACING_BORING],
    )
    assert proposal.status == "pending_human_approval"
    assert "-Keep hook crisp." in proposal.unified_diff
    assert "+Open with a 3-second concrete question." in proposal.unified_diff
    assert template_file.read_text(encoding="utf-8") == original_text

    # Applying without human approval or as agent raises E8003 and leaves file untouched.
    with pytest.raises(OperatingError) as exc_no_approval:
        manager.apply_approved_diff(proposal_id=proposal.proposal_id, decision=None)
    assert exc_no_approval.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED

    with pytest.raises(OperatingError) as exc_agent_apply:
        manager.apply_approved_diff(
            proposal_id=proposal.proposal_id,
            decision={"actor_role": "agent", "reviewer_id": "antigravity_bot"},
        )
    assert exc_agent_apply.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED
    assert template_file.read_text(encoding="utf-8") == original_text

    # Applying with verified human approval writes proposed content and updates status.
    human = HumanDecision(actor_role="human", reviewer_id="editor_zhang")
    applied = manager.apply_approved_diff(proposal_id=proposal.proposal_id, decision=human)
    assert applied.status == "approved_and_applied"
    assert applied.approved_by == "editor_zhang"
    assert template_file.read_text(encoding="utf-8") == proposed_text

    # Stale base sha256 conflict detection raises E8003.
    stale_proposal = manager.propose_diff(
        target_rel_path="prompts/course_script/v1.0.0.j2",
        proposed_content="Another edit\n",
        rationale="Second edit",
    )
    template_file.write_text("Concurrent external change\n", encoding="utf-8")
    with pytest.raises(OperatingError) as exc_sha_conflict:
        manager.apply_approved_diff(proposal_id=stale_proposal.proposal_id, decision=human)
    assert exc_sha_conflict.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED
    assert template_file.read_text(encoding="utf-8") == "Concurrent external change\n"


def test_template_diff_out_of_band_human_receipt_and_cli(tmp_path: Path) -> None:
    from operating.core.hitl.cli import main as hitl_cli_main

    prompts_dir = tmp_path / "prompts" / "course_script"
    prompts_dir.mkdir(parents=True)
    template_file = prompts_dir / "v1.0.0.j2"
    template_file.write_text("V1 content\n", encoding="utf-8")

    proposals_dir = tmp_path / "proposals"
    manager = TemplateDiffManager(repo_root=tmp_path, proposals_dir=proposals_dir)
    proposal = manager.propose_diff(
        target_rel_path="prompts/course_script/v1.0.0.j2",
        proposed_content="V1 content\nV2 improvement\n",
        rationale="Out-of-band receipt verification",
    )

    # Without out-of-band human receipt, apply with require_human_receipt=True MUST fail (E8003).
    human = HumanDecision(actor_role="human", reviewer_id="editor_zhang")
    with pytest.raises(OperatingError) as exc_no_receipt:
        manager.apply_approved_diff(
            proposal_id=proposal.proposal_id,
            decision=human,
            require_human_receipt=True,
        )
    assert exc_no_receipt.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED
    assert template_file.read_text(encoding="utf-8") == "V1 content\n"

    # Human runs local CLI `operating-hitl approve-diff` to issue out-of-band approval receipt.
    exit_code = hitl_cli_main(
        [
            "approve-diff",
            "--proposal-id",
            proposal.proposal_id,
            "--reviewer",
            "editor_zhang",
            "--repo-root",
            str(tmp_path),
            "--proposals-dir",
            str(proposals_dir),
        ]
    )
    assert exit_code == 0

    # Wrong reviewer must still be blocked even with a valid receipt for editor_zhang.
    with pytest.raises(OperatingError) as exc_wrong_reviewer:
        manager.apply_approved_diff(
            proposal_id=proposal.proposal_id,
            decision=HumanDecision(actor_role="human", reviewer_id="other_editor"),
            require_human_receipt=True,
        )
    assert exc_wrong_reviewer.value.code == ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED

    # Matching human reviewer with out-of-band receipt succeeds.
    applied = manager.apply_approved_diff(
        proposal_id=proposal.proposal_id,
        decision=human,
        require_human_receipt=True,
    )
    assert applied.status == "approved_and_applied"
    assert template_file.read_text(encoding="utf-8") == "V1 content\nV2 improvement\n"

    # Also verify human CLI Gate 1 -> rendered -> Gate 3 lifecycle and error exit code.
    gate_store = tmp_path / "hitl" / "gates.json"
    assert (
        hitl_cli_main(
            [
                "approve-topic",
                "--task-id",
                "cli-task-01",
                "--topic-id",
                "topic-01",
                "--reviewer",
                "editor_zhang",
                "--gate-store",
                str(gate_store),
            ]
        )
        == 0
    )
    assert (
        hitl_cli_main(
            [
                "mark-rendered",
                "--task-id",
                "cli-task-01",
                "--gate-store",
                str(gate_store),
            ]
        )
        == 0
    )
    HITLGateController(storage_path=gate_store).approve_final_review("cli-task-01", human)
    assert (
        hitl_cli_main(
            [
                "record-publish",
                "--task-id",
                "cli-task-01",
                "--reviewer",
                "editor_zhang",
                "--platform",
                "douyin",
                "--gate-store",
                str(gate_store),
            ]
        )
        == 0
    )
    # Re-approving an already applied proposal returns exit code 1 with structured error JSON.
    assert (
        hitl_cli_main(
            [
                "approve-diff",
                "--proposal-id",
                proposal.proposal_id,
                "--reviewer",
                "editor_zhang",
                "--repo-root",
                str(tmp_path),
                "--proposals-dir",
                str(proposals_dir),
            ]
        )
        == 1
    )
