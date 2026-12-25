"""Atomic batch state persistence and structured batch summary reporting."""

from __future__ import annotations

import json
import os
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import assert_no_exposed_secret, redact_text


class BatchItemState(BaseModel):
    """Persistent execution state for a single item within a batch run."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    base_seed: int = Field(ge=0, le=2147483647)
    status: Literal["pending", "running", "succeeded", "failed"] = "pending"
    comfyui_prompt_id: str | None = None
    attempts: int = Field(default=0, ge=0)
    failed_stage: PipelineStage | None = None
    error_code: ErrorCode | None = None
    error_message: str | None = None
    package_dir: str | None = None
    cost_cny: float = Field(default=0.0, ge=0.0)
    duration_ms: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    per_stage_ms: dict[str, int] = Field(default_factory=dict)


class BatchState(BaseModel):
    """Persistent batch execution state stored in outputs/<batch_id>/batch_state.json."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(min_length=1)
    started_at: datetime
    updated_at: datetime
    items: dict[str, BatchItemState] = Field(default_factory=dict)


class BatchSummary(BaseModel):
    """Aggregated observability and cost report stored in outputs/<batch_id>/batch_summary.json."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(min_length=1)
    total: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    skipped_resumed: int = Field(default=0, ge=0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    total_cost_cny: float = Field(ge=0.0)
    total_duration_ms: int = Field(ge=0)
    total_retries: int = Field(ge=0)
    per_stage_avg_ms: dict[str, float] = Field(default_factory=dict)
    failed_by_stage: dict[str, int] = Field(default_factory=dict)
    failed_items: list[dict[str, str]] = Field(default_factory=list)


def atomic_write_json(payload: Any, target_path: Path) -> Path:
    """Validate zero exposed secrets and atomically replace `target_path` with formatted JSON."""
    assert_no_exposed_secret(payload)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    assert_no_exposed_secret(serialized)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


def load_batch_state(state_path: Path) -> BatchState | None:
    """Load an existing BatchState JSON file if present, else return None."""
    if not state_path.is_file():
        return None
    try:
        raw = state_path.read_text(encoding="utf-8")
        return BatchState.model_validate_json(raw)
    except (OSError, ValidationError) as exc:
        raise OperatingError(
            code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Corrupted batch_state.json at {state_path}: {redact_text(str(exc))}",
            retryable=False,
            details={"state_path": str(state_path)},
        ) from exc


def write_batch_state(state: BatchState, state_path: Path) -> Path:
    """Atomically write BatchState to `state_path`."""
    return atomic_write_json(state.model_dump(mode="json"), state_path)


def build_batch_summary(state: BatchState, *, skipped_resumed: int = 0) -> BatchSummary:
    """Aggregate per-item states into a structured BatchSummary report."""
    items = list(state.items.values())
    total = len(items)
    succeeded = sum(1 for item in items if item.status == "succeeded")
    failed = sum(1 for item in items if item.status == "failed")
    pass_rate = round(succeeded / total, 6) if total > 0 else 0.0
    total_cost_cny = round(sum(item.cost_cny for item in items), 6)
    total_duration_ms = sum(item.duration_ms for item in items)
    total_retries = sum(item.retries for item in items)

    stage_totals: dict[str, list[int]] = defaultdict(list)
    failed_by_stage: dict[str, int] = defaultdict(int)
    failed_items: list[dict[str, str]] = []

    for item in items:
        for stage_name, stage_ms in item.per_stage_ms.items():
            stage_totals[stage_name].append(stage_ms)
        if item.status == "failed":
            stage_key = item.failed_stage.value if item.failed_stage is not None else "unknown"
            failed_by_stage[stage_key] += 1
            failed_items.append(
                {
                    "task_id": item.task_id,
                    "failed_stage": stage_key,
                    "error_code": item.error_code.value if item.error_code is not None else "",
                    "error_message": redact_text(item.error_message or ""),
                }
            )

    per_stage_avg_ms = {
        stage_name: round(sum(durations) / len(durations), 2)
        for stage_name, durations in sorted(stage_totals.items())
        if durations
    }

    return BatchSummary(
        batch_id=state.batch_id,
        total=total,
        succeeded=succeeded,
        failed=failed,
        skipped_resumed=skipped_resumed,
        pass_rate=pass_rate,
        total_cost_cny=total_cost_cny,
        total_duration_ms=total_duration_ms,
        total_retries=total_retries,
        per_stage_avg_ms=per_stage_avg_ms,
        failed_by_stage=dict(sorted(failed_by_stage.items())),
        failed_items=failed_items,
    )


def write_batch_summary(summary: BatchSummary, summary_path: Path) -> Path:
    """Atomically write BatchSummary to `summary_path`."""
    return atomic_write_json(summary.model_dump(mode="json"), summary_path)
