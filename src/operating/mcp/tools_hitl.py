"""MCP human-in-the-loop tools: final review recording and prompt template diff lifecycle."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from operating.clients.feishu import FeishuClient, FeishuReviewUpdate
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_value, register_secrets
from operating.config.settings import OperatingSettings, load_runtime_settings
from operating.core.hitl import (
    ContentLifecycleState,
    HITLGateController,
    RejectionTracker,
    TemplateDiffManager,
    coerce_human_decision,
)
from operating.core.schemas import MetaRecord
from operating.core.workflow import validate_publish_package

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_GATE_STORE = _REPO_ROOT / "outputs" / "hitl" / "gates.json"
_DEFAULT_REJECTION_LOG = _REPO_ROOT / "outputs" / "hitl" / "rejections.jsonl"
_DEFAULT_PROPOSALS_DIR = _REPO_ROOT / "outputs" / "proposals"
_DEFAULT_OUTPUTS_ROOT = _REPO_ROOT / "outputs"


def _find_validated_task_meta(task_id: str, outputs_root: Path) -> MetaRecord | None:
    """Locate and validate a rendered publish_package for `task_id` under `outputs_root`."""
    if not outputs_root.is_dir():
        return None
    for pkg_dir in sorted(outputs_root.glob(f"*/{task_id}/publish_package")):
        try:
            validate_publish_package(pkg_dir)
            meta = MetaRecord.model_validate(
                json.loads((pkg_dir / "meta.json").read_text(encoding="utf-8"))
            )
        except (OperatingError, OSError, ValueError):
            continue
        if meta.task_id == task_id:
            return meta
    return None


def handle_record_human_review(
    *,
    task_id: str,
    reviewer_id: str,
    actor_role: str,
    decision: str,
    rejection_tags: list[str] | None = None,
    comment: str = "",
    feishu_record_id: str | None = None,
    settings: OperatingSettings | None = None,
    feishu_client: FeishuClient | None = None,
    gate_store_path: Path | None = None,
    rejection_log_path: Path | None = None,
    outputs_root: Path | None = None,
) -> dict[str, Any]:
    """Record a verified human final-review decision with mandatory tags on rejection."""
    normalized_decision = decision.strip().lower()
    if "auto_publish" in normalized_decision or "publish_to_platform" in normalized_decision:
        raise OperatingError(
            code=ErrorCode.E8002_AUTO_PUBLISH_FORBIDDEN,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message="Automated platform publishing is permanently forbidden",
            retryable=False,
            details={"task_id": task_id, "decision": decision},
        )

    if normalized_decision not in {"approved_for_publish", "rejected"}:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message=(
                f"Invalid review decision {decision!r}; "
                "expected 'approved_for_publish' or 'rejected'"
            ),
            retryable=False,
            details={"decision": decision},
        )

    human = coerce_human_decision(
        {"actor_role": actor_role, "reviewer_id": reviewer_id, "note": comment},
        stage=PipelineStage.PUBLISH_PACKAGE,
    )

    controller = HITLGateController(storage_path=gate_store_path or _DEFAULT_GATE_STORE)
    active_outputs_root = outputs_root or _DEFAULT_OUTPUTS_ROOT
    matched_meta = _find_validated_task_meta(task_id, active_outputs_root)

    if not controller.has_record(task_id):
        # Never skip Gate 1 blindly: require a validated rendered publish package on disk.
        if matched_meta is None:
            raise OperatingError(
                code=ErrorCode.E8001_HITL_APPROVAL_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=(
                    f"Task '{task_id}' has no HITL gate record in 'rendered_pending_review' "
                    "and no validated rendered publish_package; Gate 1 approval cannot be skipped"
                ),
                retryable=False,
                details={"task_id": task_id},
            )
        controller.create_record(
            task_id=task_id,
            topic_id=matched_meta.topic_id,
            initial_state=ContentLifecycleState.RENDERED_PENDING_REVIEW,
        )

    rejection_record = None
    if normalized_decision == "approved_for_publish":
        gate_rec = controller.approve_final_review(task_id, human)
    else:
        tags = list(rejection_tags or [])
        gate_rec, rejection_record = controller.reject_final_review(
            task_id,
            human,
            tags=tags,
            comment=comment,
        )
        tracker = RejectionTracker(rejection_log_path or _DEFAULT_REJECTION_LOG)
        tracker.record_rejection(
            task_id=task_id,
            reviewer_id=human.reviewer_id,
            tags=rejection_record.tags,
            comment=rejection_record.comment,
            template_version=matched_meta.template_version if matched_meta else "v1.0.0",
            prompt_version=matched_meta.prompt_version if matched_meta else "1.0.0",
            reviewed_at=rejection_record.reviewed_at,
        )

    feishu_synced = False
    if feishu_record_id:
        active_settings = settings if settings is not None else load_runtime_settings()
        register_secrets(active_settings.all_secret_values())
        owns_client = False
        client = feishu_client
        if client is None:
            client = FeishuClient(active_settings)
            owns_client = True
        try:
            update = FeishuReviewUpdate(
                record_id=feishu_record_id,
                task_id=task_id,
                review_status=(
                    "approved_for_publish"
                    if normalized_decision == "approved_for_publish"
                    else "rejected"
                ),
                meta_summary=f"Human review ({normalized_decision}) by {human.reviewer_id}",
                rejection_record=rejection_record,
            )
            sync_res = client.write_review_result(update)
            feishu_synced = sync_res.updated
        finally:
            if owns_client:
                client.close()

    return redact_value(
        {
            "task_id": gate_rec.task_id,
            "state": gate_rec.state.value,
            "reviewer_id": human.reviewer_id,
            "decision": normalized_decision,
            "rejection_tags": [t.value for t in rejection_record.tags] if rejection_record else [],
            "feishu_synced": feishu_synced,
        }
    )


def handle_propose_template_diff(
    *,
    target_rel_path: str,
    proposed_content: str,
    rationale: str,
    related_rejection_tags: list[str] | None = None,
    repo_root: Path | None = None,
    proposals_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate a unified diff proposal for a prompts/ asset without modifying it."""
    manager = TemplateDiffManager(
        repo_root=repo_root or _REPO_ROOT,
        proposals_dir=proposals_dir or _DEFAULT_PROPOSALS_DIR,
    )
    proposal = manager.propose_diff(
        target_rel_path=target_rel_path,
        proposed_content=proposed_content,
        rationale=rationale,
        related_rejection_tags=related_rejection_tags or [],
    )
    return redact_value(proposal.model_dump(mode="json"))


def handle_apply_approved_diff(
    *,
    proposal_id: str,
    reviewer_id: str,
    actor_role: str,
    repo_root: Path | None = None,
    proposals_dir: Path | None = None,
) -> dict[str, Any]:
    """Apply a pending template diff ONLY with an out-of-band human CLI approval receipt."""
    manager = TemplateDiffManager(
        repo_root=repo_root or _REPO_ROOT,
        proposals_dir=proposals_dir or _DEFAULT_PROPOSALS_DIR,
    )
    applied = manager.apply_approved_diff(
        proposal_id=proposal_id,
        decision={"actor_role": actor_role, "reviewer_id": reviewer_id},
        require_human_receipt=True,
    )
    return redact_value(applied.model_dump(mode="json"))
