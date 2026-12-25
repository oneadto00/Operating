"""Aggregate four-dimensional video quality control evaluator."""

from __future__ import annotations

from operating.config.errors import PipelineStage
from operating.config.logging import get_logger
from operating.core.media.probe_parser import MediaProbeStats
from operating.core.qc.rules import (
    QCPolicy,
    check_av_sync,
    check_black_frames,
    check_duration,
    check_loudness,
)
from operating.core.schemas.qc import QCReport

_logger = get_logger(__name__)


def evaluate_qc(stats: MediaProbeStats, policy: QCPolicy | None = None) -> QCReport:
    """Run all four QC dimensions without short-circuiting and return a QCReport."""
    active_policy = policy if policy is not None else QCPolicy()
    checks = [
        check_duration(stats, active_policy),
        check_black_frames(stats, active_policy),
        check_loudness(stats, active_policy),
        check_av_sync(stats, active_policy),
    ]
    passed = all(item.passed for item in checks)
    first_error = next((item.error_code.value for item in checks if item.error_code), None)

    _logger.info(
        "Completed 4-dimension QC evaluation (passed=%s)",
        passed,
        extra={
            "stage": PipelineStage.QC_CHECK.value,
            "error_code": first_error,
        },
    )
    return QCReport(passed=passed, checks=checks)
