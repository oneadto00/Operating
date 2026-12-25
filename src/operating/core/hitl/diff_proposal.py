"""Unified diff proposal generator and human-approval-locked applier for prompts/ assets."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import assert_no_exposed_secret, redact_text
from operating.core.hitl.gates import HumanDecision, coerce_human_decision
from operating.core.schemas import RejectionReasonTag

_logger = get_logger(__name__)
_PROPOSAL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class HumanApprovalReceipt(BaseModel):
    """Out-of-band human CLI approval receipt required before MCP can apply a template diff."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    target_rel_path: str = Field(min_length=1)
    base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved_by: str = Field(min_length=1)
    approved_at: datetime
    approval_channel: Literal["human_cli"] = "human_cli"
    receipt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def _compute_receipt_sha256(
    *,
    proposal_id: str,
    target_rel_path: str,
    base_sha256: str,
    approved_by: str,
    approval_channel: str,
) -> str:
    canonical = f"{proposal_id}|{target_rel_path}|{base_sha256}|{approved_by}|{approval_channel}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class TemplateDiffProposal(BaseModel):
    """Auditable unified-diff modification proposal targeting a file inside prompts/."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    target_rel_path: str = Field(min_length=1)
    base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    proposed_content: str
    unified_diff: str
    rationale: str = Field(min_length=1)
    related_rejection_tags: list[RejectionReasonTag] = Field(default_factory=list)
    status: Literal["pending_human_approval", "approved_and_applied", "rejected"] = (
        "pending_human_approval"
    )
    created_at: datetime
    approved_by: str | None = None
    approved_at: datetime | None = None


def _atomic_write_text(content: str, target_path: Path) -> None:
    assert_no_exposed_secret(content)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TemplateDiffManager:
    """Strictly read-only diff proposer and human-approval-gated applier scoped to prompts/."""

    def __init__(self, repo_root: Path, proposals_dir: Path) -> None:
        self._repo_root = repo_root.resolve()
        self._prompts_dir = (self._repo_root / "prompts").resolve()
        self._proposals_dir = proposals_dir

    def _resolve_prompts_target(self, target_rel_path: str) -> tuple[str, Path]:
        cleaned = target_rel_path.strip().replace("\\", "/")
        raw_path = Path(cleaned)
        if (
            not cleaned
            or raw_path.is_absolute()
            or ".." in raw_path.parts
            or not raw_path.parts
            or raw_path.parts[0] != "prompts"
        ):
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Template diff target must be a safe relative path inside 'prompts/', "
                    f"got {target_rel_path!r}"
                ),
                retryable=False,
                details={"target_rel_path": target_rel_path},
            )

        resolved = (self._repo_root / raw_path).resolve()
        if not resolved.is_relative_to(self._prompts_dir) or resolved == self._prompts_dir:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Template diff target escapes 'prompts/' boundary: {target_rel_path!r}",
                retryable=False,
                details={"target_rel_path": target_rel_path},
            )
        if not resolved.is_file():
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Template target file does not exist: {cleaned}",
                retryable=False,
                details={"target_rel_path": cleaned},
            )

        norm_rel = resolved.relative_to(self._repo_root).as_posix()
        return norm_rel, resolved

    def _proposal_path(self, proposal_id: str) -> Path:
        if not _PROPOSAL_ID_RE.fullmatch(proposal_id):
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Invalid proposal_id format: {proposal_id!r}",
                retryable=False,
                details={"proposal_id": proposal_id},
            )
        return self._proposals_dir / f"{proposal_id}.json"

    def propose_diff(
        self,
        *,
        target_rel_path: str,
        proposed_content: str,
        rationale: str,
        related_rejection_tags: Sequence[RejectionReasonTag | str] = (),
    ) -> TemplateDiffProposal:
        """Generate and persist a unified diff proposal without modifying target file."""
        norm_rel, target_path = self._resolve_prompts_target(target_rel_path)
        assert_no_exposed_secret(proposed_content)
        safe_rationale = redact_text(rationale.strip())
        if not safe_rationale:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message="Template diff proposal requires a non-empty rationale",
                retryable=False,
            )

        parsed_tags: list[RejectionReasonTag] = []
        for raw_tag in related_rejection_tags:
            if isinstance(raw_tag, RejectionReasonTag):
                parsed_tags.append(raw_tag)
            else:
                try:
                    parsed_tags.append(RejectionReasonTag(str(raw_tag)))
                except ValueError as exc:
                    raise OperatingError(
                        code=ErrorCode.E2002_SCHEMA_INVALID,
                        stage=PipelineStage.SCRIPT_GEN,
                        message=f"Unsupported RejectionReasonTag: {raw_tag!r}",
                        retryable=False,
                        details={"tag": str(raw_tag)},
                    ) from exc

        original_bytes = target_path.read_bytes()
        base_sha256 = _sha256_bytes(original_bytes)
        original_text = original_bytes.decode("utf-8")

        diff_lines = list(
            difflib.unified_diff(
                original_text.splitlines(keepends=True),
                proposed_content.splitlines(keepends=True),
                fromfile=f"a/{norm_rel}",
                tofile=f"b/{norm_rel}",
            )
        )
        unified_diff = "".join(diff_lines)
        proposal_id = f"prop-{uuid.uuid4().hex[:12]}"
        proposal = TemplateDiffProposal(
            proposal_id=proposal_id,
            target_rel_path=norm_rel,
            base_sha256=base_sha256,
            proposed_content=proposed_content,
            unified_diff=unified_diff,
            rationale=safe_rationale,
            related_rejection_tags=parsed_tags,
            status="pending_human_approval",
            created_at=datetime.now(tz=UTC),
        )
        _atomic_write_text(
            json.dumps(proposal.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            self._proposal_path(proposal_id),
        )
        _logger.info(
            "Template diff proposal created (proposal_id=%s, target=%s)",
            proposal_id,
            norm_rel,
            extra={"stage": PipelineStage.SCRIPT_GEN.value},
        )
        return proposal

    def load_proposal(self, proposal_id: str) -> TemplateDiffProposal:
        """Load an existing TemplateDiffProposal by ID."""
        prop_path = self._proposal_path(proposal_id)
        if not prop_path.is_file():
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Template diff proposal not found: {proposal_id}",
                retryable=False,
                details={"proposal_id": proposal_id},
            )
        return TemplateDiffProposal.model_validate_json(prop_path.read_text(encoding="utf-8"))

    def _approval_receipt_path(self, proposal_id: str) -> Path:
        if not _PROPOSAL_ID_RE.fullmatch(proposal_id):
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Invalid proposal_id format: {proposal_id!r}",
                retryable=False,
                details={"proposal_id": proposal_id},
            )
        return self._proposals_dir / "approvals" / f"{proposal_id}.approval.json"

    def approve_proposal(
        self,
        *,
        proposal_id: str,
        decision: HumanDecision | Mapping[str, Any] | None,
    ) -> HumanApprovalReceipt:
        """Issue an out-of-band human CLI approval receipt for a pending template diff proposal."""
        human = coerce_human_decision(
            decision,
            stage=PipelineStage.SCRIPT_GEN,
            error_code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
        )
        proposal = self.load_proposal(proposal_id)
        if proposal.status != "pending_human_approval":
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Template diff proposal '{proposal_id}' is not pending approval "
                    f"(status={proposal.status})"
                ),
                retryable=False,
                details={"proposal_id": proposal_id, "status": proposal.status},
            )

        _, target_path = self._resolve_prompts_target(proposal.target_rel_path)
        current_sha256 = _sha256_bytes(target_path.read_bytes())
        if current_sha256 != proposal.base_sha256:
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Target file '{proposal.target_rel_path}' changed since proposal "
                    f"'{proposal_id}' was created (base sha256 mismatch)"
                ),
                retryable=False,
                details={
                    "proposal_id": proposal_id,
                    "expected_sha256": proposal.base_sha256,
                    "actual_sha256": current_sha256,
                },
            )

        receipt = HumanApprovalReceipt(
            proposal_id=proposal.proposal_id,
            target_rel_path=proposal.target_rel_path,
            base_sha256=proposal.base_sha256,
            approved_by=human.reviewer_id,
            approved_at=human.decided_at,
            approval_channel="human_cli",
            receipt_sha256=_compute_receipt_sha256(
                proposal_id=proposal.proposal_id,
                target_rel_path=proposal.target_rel_path,
                base_sha256=proposal.base_sha256,
                approved_by=human.reviewer_id,
                approval_channel="human_cli",
            ),
        )
        _atomic_write_text(
            json.dumps(receipt.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            self._approval_receipt_path(proposal_id),
        )
        _logger.info(
            "Out-of-band human approval receipt issued (proposal_id=%s, reviewer=%s)",
            proposal_id,
            human.reviewer_id,
            extra={"stage": PipelineStage.SCRIPT_GEN.value},
        )
        return receipt

    def load_approval_receipt(self, proposal_id: str) -> HumanApprovalReceipt | None:
        """Load an out-of-band human approval receipt if present."""
        receipt_path = self._approval_receipt_path(proposal_id)
        if not receipt_path.is_file():
            return None
        return HumanApprovalReceipt.model_validate_json(receipt_path.read_text(encoding="utf-8"))

    def _verify_human_receipt(
        self,
        proposal: TemplateDiffProposal,
        human: HumanDecision,
    ) -> HumanApprovalReceipt:
        receipt = self.load_approval_receipt(proposal.proposal_id)
        if receipt is None:
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Missing out-of-band human CLI approval receipt for proposal "
                    f"'{proposal.proposal_id}'; run 'operating-hitl approve-diff' first"
                ),
                retryable=False,
                details={"proposal_id": proposal.proposal_id},
            )
        expected_hash = _compute_receipt_sha256(
            proposal_id=receipt.proposal_id,
            target_rel_path=receipt.target_rel_path,
            base_sha256=receipt.base_sha256,
            approved_by=receipt.approved_by,
            approval_channel=receipt.approval_channel,
        )
        if (
            receipt.receipt_sha256 != expected_hash
            or receipt.proposal_id != proposal.proposal_id
            or receipt.target_rel_path != proposal.target_rel_path
            or receipt.base_sha256 != proposal.base_sha256
            or receipt.approved_by != human.reviewer_id
        ):
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Out-of-band human approval receipt mismatch for proposal "
                    f"'{proposal.proposal_id}'"
                ),
                retryable=False,
                details={"proposal_id": proposal.proposal_id},
            )
        return receipt

    def apply_approved_diff(
        self,
        *,
        proposal_id: str,
        decision: HumanDecision | Mapping[str, Any] | None,
        require_human_receipt: bool = False,
    ) -> TemplateDiffProposal:
        """Apply a pending diff proposal ONLY after verified human approval and sha256 match."""
        human = coerce_human_decision(
            decision,
            stage=PipelineStage.SCRIPT_GEN,
            error_code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
        )
        proposal = self.load_proposal(proposal_id)
        if proposal.status != "pending_human_approval":
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Template diff proposal '{proposal_id}' is not pending approval "
                    f"(status={proposal.status})"
                ),
                retryable=False,
                details={"proposal_id": proposal_id, "status": proposal.status},
            )

        if require_human_receipt:
            self._verify_human_receipt(proposal, human)

        _, target_path = self._resolve_prompts_target(proposal.target_rel_path)
        current_sha256 = _sha256_bytes(target_path.read_bytes())
        if current_sha256 != proposal.base_sha256:
            raise OperatingError(
                code=ErrorCode.E8003_TEMPLATE_DIFF_UNAPPROVED,
                stage=PipelineStage.SCRIPT_GEN,
                message=(
                    f"Target file '{proposal.target_rel_path}' changed since proposal "
                    f"'{proposal_id}' was created (base sha256 mismatch)"
                ),
                retryable=False,
                details={
                    "proposal_id": proposal_id,
                    "expected_sha256": proposal.base_sha256,
                    "actual_sha256": current_sha256,
                },
            )

        _atomic_write_text(proposal.proposed_content, target_path)
        updated = proposal.model_copy(
            update={
                "status": "approved_and_applied",
                "approved_by": human.reviewer_id,
                "approved_at": human.decided_at,
            }
        )
        _atomic_write_text(
            json.dumps(updated.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            self._proposal_path(proposal_id),
        )

        audit_record = {
            "proposal_id": proposal_id,
            "target_rel_path": updated.target_rel_path,
            "approved_by": human.reviewer_id,
            "approved_at": human.decided_at.isoformat(),
            "base_sha256": updated.base_sha256,
            "new_sha256": _sha256_bytes(updated.proposed_content.encode("utf-8")),
        }
        audit_path = self._proposals_dir / "audit.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(audit_record, ensure_ascii=False) + "\n")

        _logger.info(
            "Template diff proposal applied after human approval (proposal_id=%s, reviewer=%s)",
            proposal_id,
            human.reviewer_id,
            extra={"stage": PipelineStage.SCRIPT_GEN.value},
        )
        return updated
