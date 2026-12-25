"""Rejection reason tag persistence and frequency analytics for template feedback loops."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import assert_no_exposed_secret, redact_text
from operating.core.schemas import RejectionReasonTag, RejectionRecord


class RejectionLogEntry(BaseModel):
    """Single persisted rejection record linked to template and prompt versions."""

    model_config = ConfigDict(extra="forbid")

    record: RejectionRecord
    template_version: str = Field(default="v1.0.0", min_length=1)
    prompt_version: str = Field(default="1.0.0", min_length=1)


class RejectionAnalytics(BaseModel):
    """Aggregated rejection counts, tag ratios, top tags, and template breakdown."""

    model_config = ConfigDict(extra="forbid")

    total_rejections: int = Field(default=0, ge=0)
    tag_counts: dict[RejectionReasonTag, int] = Field(default_factory=dict)
    tag_ratios: dict[RejectionReasonTag, float] = Field(default_factory=dict)
    top_tags: list[RejectionReasonTag] = Field(default_factory=list)
    by_template_version: dict[str, int] = Field(default_factory=dict)


class RejectionTracker:
    """Append-only JSONL rejection feedback tracker and root-cause aggregator."""

    def __init__(self, log_path: Path) -> None:
        self._log_path = log_path

    @property
    def log_path(self) -> Path:
        """Path to the JSONL rejection log file."""
        return self._log_path

    def record_rejection(
        self,
        *,
        task_id: str,
        reviewer_id: str,
        tags: Sequence[RejectionReasonTag | str],
        comment: str,
        template_version: str = "v1.0.0",
        prompt_version: str = "1.0.0",
        reviewed_at: datetime | None = None,
    ) -> RejectionLogEntry:
        """Validate tags, redact comment, and append one rejection entry to JSONL."""
        if not tags:
            raise OperatingError(
                code=ErrorCode.E8004_REJECTION_TAG_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message="Recording a rejection requires at least one standard RejectionReasonTag",
                retryable=False,
                details={"task_id": task_id},
            )

        parsed_tags: list[RejectionReasonTag] = []
        for raw_tag in tags:
            if isinstance(raw_tag, RejectionReasonTag):
                parsed_tags.append(raw_tag)
            else:
                try:
                    parsed_tags.append(RejectionReasonTag(str(raw_tag)))
                except ValueError as exc:
                    raise OperatingError(
                        code=ErrorCode.E2002_SCHEMA_INVALID,
                        stage=PipelineStage.PUBLISH_PACKAGE,
                        message=f"Unsupported RejectionReasonTag: {raw_tag!r}",
                        retryable=False,
                        details={"tag": str(raw_tag)},
                    ) from exc

        safe_comment = redact_text(comment.strip() or "Rejected by human reviewer")
        record = RejectionRecord(
            task_id=task_id,
            reviewer_id=reviewer_id.strip(),
            reviewed_at=reviewed_at or datetime.now(tz=UTC),
            tags=parsed_tags,
            comment=safe_comment,
        )
        entry = RejectionLogEntry(
            record=record,
            template_version=template_version,
            prompt_version=prompt_version,
        )
        line = entry.model_dump_json()
        assert_no_exposed_secret(line)

        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return entry

    def load_entries(self) -> list[RejectionLogEntry]:
        """Read all persisted rejection entries from JSONL (returns empty list if absent)."""
        if not self._log_path.is_file():
            return []
        entries: list[RejectionLogEntry] = []
        for raw_line in self._log_path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            entries.append(RejectionLogEntry.model_validate_json(stripped))
        return entries

    def summarize(self) -> RejectionAnalytics:
        """Compute rejection totals, tag frequencies, ratios, top tags, and template stats."""
        entries = self.load_entries()
        total = len(entries)
        if total == 0:
            return RejectionAnalytics()

        tag_counter: Counter[RejectionReasonTag] = Counter()
        template_counter: Counter[str] = Counter()
        for entry in entries:
            template_counter[entry.template_version] += 1
            for tag in entry.record.tags:
                tag_counter[tag] += 1

        ordered_tags = sorted(tag_counter.keys(), key=lambda t: (-tag_counter[t], t.value))
        tag_counts = {tag: tag_counter[tag] for tag in ordered_tags}
        tag_ratios = {tag: round(tag_counter[tag] / total, 4) for tag in ordered_tags}
        by_template = dict(sorted(template_counter.items()))

        return RejectionAnalytics(
            total_rejections=total,
            tag_counts=tag_counts,
            tag_ratios=tag_ratios,
            top_tags=ordered_tags,
            by_template_version=by_template,
        )
