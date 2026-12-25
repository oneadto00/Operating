"""Human-in-the-loop three-gate lifecycle state machine and auto-publish blocker."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, NoReturn

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import assert_no_exposed_secret, redact_text
from operating.core.schemas import RejectionReasonTag, RejectionRecord

_logger = get_logger(__name__)


class ContentLifecycleState(StrEnum):
    """Canonical human-in-the-loop lifecycle stages for a single course short video."""

    DRAFT_TOPIC = "draft_topic"
    TOPIC_APPROVED = "topic_approved"
    RENDERED_PENDING_REVIEW = "rendered_pending_review"
    FINAL_APPROVED = "final_approved"
    REJECTED = "rejected"
    MANUALLY_PUBLISHED_RECORDED = "manually_published_recorded"


class HumanDecision(BaseModel):
    """Verified human approval record strictly rejecting agent or empty-reviewer inputs."""

    model_config = ConfigDict(extra="forbid")

    actor_role: Literal["human"]
    reviewer_id: str = Field(min_length=1)
    decided_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    note: str = ""

    @field_validator("actor_role", mode="before")
    @classmethod
    def _enforce_human_actor(cls, value: Any) -> Literal["human"]:
        if value != "human":
            raise OperatingError(
                code=ErrorCode.E8001_HITL_APPROVAL_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=(
                    f"Human approval is mandatory at HITL gates; actor_role={value!r} is forbidden"
                ),
                retryable=False,
                details={"actor_role": str(value)},
            )
        return "human"

    @field_validator("reviewer_id", mode="before")
    @classmethod
    def _enforce_non_empty_reviewer(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise OperatingError(
                code=ErrorCode.E8001_HITL_APPROVAL_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message="Human decision requires a non-empty reviewer_id",
                retryable=False,
                details={"field": "reviewer_id"},
            )
        return value.strip()


def coerce_human_decision(
    decision: HumanDecision | Mapping[str, Any] | None,
    *,
    stage: PipelineStage,
    error_code: ErrorCode = ErrorCode.E8001_HITL_APPROVAL_REQUIRED,
) -> HumanDecision:
    """Validate a HumanDecision object or mapping and raise structured error on violations."""
    if decision is None:
        raise OperatingError(
            code=error_code,
            stage=stage,
            message="Explicit human approval decision is required",
            retryable=False,
        )
    if isinstance(decision, HumanDecision):
        return decision
    try:
        return HumanDecision.model_validate(dict(decision))
    except OperatingError as exc:
        raise OperatingError(
            code=error_code,
            stage=stage,
            message=exc.message,
            retryable=False,
            details=exc.details,
        ) from exc
    except ValidationError as exc:
        raise OperatingError(
            code=error_code,
            stage=stage,
            message=f"Invalid human decision payload: {redact_text(str(exc))}",
            retryable=False,
        ) from exc


class GateTransitionEvent(BaseModel):
    """Immutable audit log entry for a single HITL lifecycle transition."""

    model_config = ConfigDict(extra="forbid")

    from_state: ContentLifecycleState
    to_state: ContentLifecycleState
    actor_role: Literal["human", "system"]
    actor_id: str = Field(min_length=1)
    decided_at: datetime
    note: str = ""
    rejection_tags: list[RejectionReasonTag] = Field(default_factory=list)


class ContentGateRecord(BaseModel):
    """Current HITL lifecycle state and transition audit trail for one task."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    state: ContentLifecycleState = ContentLifecycleState.DRAFT_TOPIC
    history: list[GateTransitionEvent] = Field(default_factory=list)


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


def _parse_rejection_tags(tags: Sequence[RejectionReasonTag | str]) -> list[RejectionReasonTag]:
    if not tags:
        raise OperatingError(
            code=ErrorCode.E8004_REJECTION_TAG_REQUIRED,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message="At least one standard RejectionReasonTag is required when rejecting content",
            retryable=False,
            details={"field": "tags"},
        )
    parsed: list[RejectionReasonTag] = []
    for raw in tags:
        if isinstance(raw, RejectionReasonTag):
            parsed.append(raw)
        else:
            try:
                parsed.append(RejectionReasonTag(str(raw)))
            except ValueError as exc:
                raise OperatingError(
                    code=ErrorCode.E2002_SCHEMA_INVALID,
                    stage=PipelineStage.PUBLISH_PACKAGE,
                    message=f"Unsupported RejectionReasonTag: {raw!r}",
                    retryable=False,
                    details={"tag": str(raw)},
                ) from exc
    return parsed


class HITLGateController:
    """Enforce mandatory human approval at topic, final-review, and publish gates."""

    def __init__(self, storage_path: Path | None = None) -> None:
        self._storage_path = storage_path
        self._records: dict[str, ContentGateRecord] = {}
        if self._storage_path is not None and self._storage_path.is_file():
            self._load()

    def _load(self) -> None:
        if self._storage_path is None or not self._storage_path.is_file():
            return
        raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            self._records = {
                str(task_id): ContentGateRecord.model_validate(item)
                for task_id, item in raw.items()
            }

    def _save(self) -> None:
        if self._storage_path is None:
            return
        payload = {
            task_id: rec.model_dump(mode="json") for task_id, rec in sorted(self._records.items())
        }
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(serialized, self._storage_path)

    def create_record(
        self,
        task_id: str,
        topic_id: str,
        *,
        initial_state: ContentLifecycleState = ContentLifecycleState.DRAFT_TOPIC,
    ) -> ContentGateRecord:
        """Create and persist a new ContentGateRecord."""
        record = ContentGateRecord(task_id=task_id, topic_id=topic_id, state=initial_state)
        self._records[task_id] = record
        self._save()
        return record.model_copy(deep=True)

    def has_record(self, task_id: str) -> bool:
        """Return True if a gate record exists for `task_id`."""
        return task_id in self._records

    def get_record(self, task_id: str) -> ContentGateRecord:
        """Return a deep copy of the gate record for `task_id`."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        return record.model_copy(deep=True)

    def _require_state(
        self,
        record: ContentGateRecord,
        expected: ContentLifecycleState,
        *,
        stage: PipelineStage,
    ) -> None:
        if record.state != expected:
            raise OperatingError(
                code=ErrorCode.E8001_HITL_APPROVAL_REQUIRED,
                stage=stage,
                message=(
                    f"Task '{record.task_id}' must be in state '{expected.value}' "
                    f"(current: '{record.state.value}')"
                ),
                retryable=False,
                details={
                    "task_id": record.task_id,
                    "current_state": record.state.value,
                    "expected_state": expected.value,
                },
            )

    def approve_topic(
        self,
        task_id: str,
        decision: HumanDecision | Mapping[str, Any],
    ) -> ContentGateRecord:
        """Gate 1 (Topic Approval): human-only transition draft_topic -> topic_approved."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        human = coerce_human_decision(decision, stage=PipelineStage.TOPIC_LOAD)
        self._require_state(
            record, ContentLifecycleState.DRAFT_TOPIC, stage=PipelineStage.TOPIC_LOAD
        )

        event = GateTransitionEvent(
            from_state=record.state,
            to_state=ContentLifecycleState.TOPIC_APPROVED,
            actor_role="human",
            actor_id=human.reviewer_id,
            decided_at=human.decided_at,
            note=redact_text(human.note),
        )
        record.state = ContentLifecycleState.TOPIC_APPROVED
        record.history.append(event)
        self._save()
        _logger.info(
            "HITL Gate 1 topic approved (task_id=%s, reviewer=%s)",
            task_id,
            human.reviewer_id,
            extra={"stage": PipelineStage.TOPIC_LOAD.value, "task_id": task_id},
        )
        return record.model_copy(deep=True)

    def mark_rendered_pending_review(
        self,
        task_id: str,
        *,
        system_id: str = "comfyui_workflow",
    ) -> ContentGateRecord:
        """System transition topic_approved -> rendered_pending_review after ComfyUI finishes."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        self._require_state(
            record,
            ContentLifecycleState.TOPIC_APPROVED,
            stage=PipelineStage.TOPIC_LOAD,
        )
        event = GateTransitionEvent(
            from_state=record.state,
            to_state=ContentLifecycleState.RENDERED_PENDING_REVIEW,
            actor_role="system",
            actor_id=system_id,
            decided_at=datetime.now(tz=UTC),
            note="Rendered via ComfyUI workflow; awaiting human final review",
        )
        record.state = ContentLifecycleState.RENDERED_PENDING_REVIEW
        record.history.append(event)
        self._save()
        return record.model_copy(deep=True)

    def approve_final_review(
        self,
        task_id: str,
        decision: HumanDecision | Mapping[str, Any],
    ) -> ContentGateRecord:
        """Gate 2 (Final Review Approval): human-only transition -> final_approved."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        human = coerce_human_decision(decision, stage=PipelineStage.PUBLISH_PACKAGE)
        self._require_state(
            record,
            ContentLifecycleState.RENDERED_PENDING_REVIEW,
            stage=PipelineStage.PUBLISH_PACKAGE,
        )
        event = GateTransitionEvent(
            from_state=record.state,
            to_state=ContentLifecycleState.FINAL_APPROVED,
            actor_role="human",
            actor_id=human.reviewer_id,
            decided_at=human.decided_at,
            note=redact_text(human.note),
        )
        record.state = ContentLifecycleState.FINAL_APPROVED
        record.history.append(event)
        self._save()
        _logger.info(
            "HITL Gate 2 final review approved (task_id=%s, reviewer=%s)",
            task_id,
            human.reviewer_id,
            extra={"stage": PipelineStage.PUBLISH_PACKAGE.value, "task_id": task_id},
        )
        return record.model_copy(deep=True)

    def reject_final_review(
        self,
        task_id: str,
        decision: HumanDecision | Mapping[str, Any],
        *,
        tags: Sequence[RejectionReasonTag | str],
        comment: str = "",
    ) -> tuple[ContentGateRecord, RejectionRecord]:
        """Gate 2 (Final Review Rejection): human-only reject transition with mandatory tags."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        human = coerce_human_decision(decision, stage=PipelineStage.PUBLISH_PACKAGE)
        self._require_state(
            record,
            ContentLifecycleState.RENDERED_PENDING_REVIEW,
            stage=PipelineStage.PUBLISH_PACKAGE,
        )
        parsed_tags = _parse_rejection_tags(tags)
        safe_comment = redact_text(comment.strip() or human.note.strip() or "Rejected by reviewer")
        rejection_record = RejectionRecord(
            task_id=task_id,
            reviewer_id=human.reviewer_id,
            reviewed_at=human.decided_at,
            tags=parsed_tags,
            comment=safe_comment,
        )
        event = GateTransitionEvent(
            from_state=record.state,
            to_state=ContentLifecycleState.REJECTED,
            actor_role="human",
            actor_id=human.reviewer_id,
            decided_at=human.decided_at,
            note=safe_comment,
            rejection_tags=parsed_tags,
        )
        record.state = ContentLifecycleState.REJECTED
        record.history.append(event)
        self._save()
        _logger.info(
            "HITL Gate 2 final review rejected (task_id=%s, reviewer=%s, tags=%s)",
            task_id,
            human.reviewer_id,
            [t.value for t in parsed_tags],
            extra={"stage": PipelineStage.PUBLISH_PACKAGE.value, "task_id": task_id},
        )
        return record.model_copy(deep=True), rejection_record

    def record_manual_publish(
        self,
        task_id: str,
        decision: HumanDecision | Mapping[str, Any],
        *,
        platform: str = "",
        publish_url: str = "",
    ) -> ContentGateRecord:
        """Gate 3 (Manual Publish Audit): human-only record after external manual upload."""
        record = self._records.get(task_id)
        if record is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=f"HITL gate record not found for task_id='{task_id}'",
                retryable=False,
                details={"task_id": task_id},
            )
        human = coerce_human_decision(decision, stage=PipelineStage.PUBLISH_PACKAGE)
        self._require_state(
            record,
            ContentLifecycleState.FINAL_APPROVED,
            stage=PipelineStage.PUBLISH_PACKAGE,
        )
        note_parts = [
            part for part in (human.note.strip(), platform.strip(), publish_url.strip()) if part
        ]
        event = GateTransitionEvent(
            from_state=record.state,
            to_state=ContentLifecycleState.MANUALLY_PUBLISHED_RECORDED,
            actor_role="human",
            actor_id=human.reviewer_id,
            decided_at=human.decided_at,
            note=redact_text(" | ".join(note_parts) or "Manual publish recorded"),
        )
        record.state = ContentLifecycleState.MANUALLY_PUBLISHED_RECORDED
        record.history.append(event)
        self._save()
        return record.model_copy(deep=True)

    def trigger_auto_publish(self, task_id: str, *, platform: str = "") -> NoReturn:
        """Permanently block any attempt at automated platform publishing."""
        raise OperatingError(
            code=ErrorCode.E8002_AUTO_PUBLISH_FORBIDDEN,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message=(
                "Automated platform publishing is permanently forbidden; "
                "publishing must be executed manually by a human operator"
            ),
            retryable=False,
            details={"task_id": task_id, "platform": platform},
        )
