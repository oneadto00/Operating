"""MCP batch evaluation tool aggregating batch_summary, meta.json, QC, cost, and rejections."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from operating.batch.reporter import BatchSummary
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_value
from operating.core.hitl import RejectionAnalytics, RejectionTracker
from operating.core.schemas import MetaRecord


def handle_evaluate_batch(
    *,
    batch_dir: str,
    rejection_log_path: str | None = None,
) -> dict[str, Any]:
    """Aggregate batch_summary.json, meta.json files, QC pass rates, cost CNY, and rejections."""
    root = Path(batch_dir)
    if not root.is_dir():
        raise OperatingError(
            code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
            stage=PipelineStage.PUBLISH_PACKAGE,
            message=f"Batch directory does not exist: {root}",
            retryable=False,
            details={"batch_dir": str(root)},
        )

    summary_path = root / "batch_summary.json"
    summary_data: BatchSummary | None = None
    if summary_path.is_file():
        summary_data = BatchSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))

    meta_paths = sorted(root.glob("*/publish_package/meta.json"))
    meta_records: list[MetaRecord] = [
        MetaRecord.model_validate_json(path.read_text(encoding="utf-8")) for path in meta_paths
    ]

    meta_count = len(meta_records)
    qc_passed_count = sum(
        1 for rec in meta_records if rec.qc_result is not None and rec.qc_result.passed
    )
    compliance_passed_count = sum(1 for rec in meta_records if rec.compliance_result.passed)
    total_cost_cny = round(sum(rec.total_cost_cny for rec in meta_records), 6)
    avg_cost_cny = round(total_cost_cny / meta_count, 6) if meta_count > 0 else 0.0
    total_duration_ms = sum(rec.total_duration_ms for rec in meta_records)
    total_retries = sum(rec.total_retries for rec in meta_records)

    stage_durations: dict[str, list[int]] = defaultdict(list)
    failed_by_stage: dict[str, int] = defaultdict(int)
    for rec in meta_records:
        for step in rec.steps:
            stage_durations[step.stage.value].append(step.duration_ms)
            if step.status == "failed":
                failed_by_stage[step.stage.value] += 1

    if summary_data is not None:
        for stage_key, count in summary_data.failed_by_stage.items():
            failed_by_stage[stage_key] = max(failed_by_stage[stage_key], count)

    per_stage_avg_ms = {
        stage: round(sum(vals) / len(vals), 2)
        for stage, vals in sorted(stage_durations.items())
        if vals
    }

    if rejection_log_path:
        analytics = RejectionTracker(Path(rejection_log_path)).summarize()
    else:
        analytics = RejectionAnalytics()

    batch_id = (
        summary_data.batch_id
        if summary_data is not None
        else (meta_records[0].batch_id if meta_records else root.name)
    )
    total_tasks = summary_data.total if summary_data is not None else meta_count
    qc_pass_rate = round(qc_passed_count / meta_count, 6) if meta_count > 0 else 0.0

    return redact_value(
        {
            "batch_id": batch_id,
            "batch_dir": str(root),
            "total_tasks": total_tasks,
            "meta_records_found": meta_count,
            "qc_passed_count": qc_passed_count,
            "qc_pass_rate": qc_pass_rate,
            "compliance_passed_count": compliance_passed_count,
            "total_cost_cny": total_cost_cny,
            "avg_cost_cny": avg_cost_cny,
            "total_duration_ms": total_duration_ms,
            "total_retries": total_retries,
            "per_stage_avg_ms": per_stage_avg_ms,
            "failed_by_stage": dict(sorted(failed_by_stage.items())),
            "batch_summary": summary_data.model_dump(mode="json") if summary_data else None,
            "rejection_analytics": analytics.model_dump(mode="json"),
        }
    )
