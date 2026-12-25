"""Four-dimensional quality control policy and per-dimension evaluation rules."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode
from operating.core.media.probe_parser import MediaProbeStats
from operating.core.schemas.qc import QCCheckItem


class QCPolicy(BaseModel):
    """Thresholds aligned 1:1 with tests/contracts/qc_policy.schema.json."""

    model_config = ConfigDict(extra="forbid")

    min_duration_sec: float = Field(default=15.0, ge=1.0)
    max_duration_sec: float = Field(default=90.0, le=600.0)
    max_total_black_sec: float = Field(default=0.5, ge=0.0)
    max_single_black_sec: float = Field(default=0.3, ge=0.0)
    min_lufs: float = Field(default=-18.0, ge=-40.0, le=-5.0)
    max_lufs: float = Field(default=-14.0, ge=-40.0, le=-5.0)
    max_true_peak_dbtp: float = Field(default=-1.0, ge=-10.0, le=0.0)
    max_av_sync_offset_ms: float = Field(default=80.0, ge=0.0, le=1000.0)


def check_duration(stats: MediaProbeStats, policy: QCPolicy) -> QCCheckItem:
    """Verify video duration falls within `[min_duration_sec, max_duration_sec]`."""
    measured = round(stats.video_duration_sec, 3)
    passed = policy.min_duration_sec <= stats.video_duration_sec <= policy.max_duration_sec
    return QCCheckItem(
        dimension="duration",
        passed=passed,
        measured_value=measured,
        threshold_desc=f"{policy.min_duration_sec:g}s <= duration <= {policy.max_duration_sec:g}s",
        error_code=None if passed else ErrorCode.E5001_QC_DURATION_FAIL,
    )


def check_black_frames(stats: MediaProbeStats, policy: QCPolicy) -> QCCheckItem:
    """Verify total and single black-frame intervals stay within policy thresholds."""
    total_black = round(sum(item.duration_sec for item in stats.black_intervals), 4)
    max_single = max((item.duration_sec for item in stats.black_intervals), default=0.0)
    passed = total_black <= policy.max_total_black_sec and max_single <= policy.max_single_black_sec
    return QCCheckItem(
        dimension="black_frame",
        passed=passed,
        measured_value=total_black,
        threshold_desc=(
            f"total <= {policy.max_total_black_sec:g}s and "
            f"single <= {policy.max_single_black_sec:g}s"
        ),
        error_code=None if passed else ErrorCode.E5002_QC_BLACKFRAME_FAIL,
    )


def check_loudness(stats: MediaProbeStats, policy: QCPolicy) -> QCCheckItem:
    """Verify integrated loudness (LUFS) and true peak (dBTP) meet EBU R128 bounds."""
    lufs_ok = policy.min_lufs <= stats.integrated_lufs <= policy.max_lufs
    tp_ok = stats.true_peak_dbtp <= policy.max_true_peak_dbtp
    passed = lufs_ok and tp_ok
    return QCCheckItem(
        dimension="loudness",
        passed=passed,
        measured_value=round(stats.integrated_lufs, 3),
        threshold_desc=(
            f"{policy.min_lufs:g} <= LUFS <= {policy.max_lufs:g} and "
            f"TP <= {policy.max_true_peak_dbtp:g} dBTP"
        ),
        error_code=None if passed else ErrorCode.E5003_QC_LOUDNESS_FAIL,
    )


def check_av_sync(stats: MediaProbeStats, policy: QCPolicy) -> QCCheckItem:
    """Verify audio/video duration and start-PTS offset remain within tolerance (ms)."""
    duration_diff_ms = abs(stats.video_duration_sec - stats.audio_duration_sec) * 1000.0
    start_diff_ms = abs(stats.video_start_time_sec - stats.audio_start_time_sec) * 1000.0
    offset_ms = round(max(duration_diff_ms, start_diff_ms), 3)
    passed = offset_ms <= policy.max_av_sync_offset_ms
    return QCCheckItem(
        dimension="av_sync",
        passed=passed,
        measured_value=offset_ms,
        threshold_desc=f"offset <= {policy.max_av_sync_offset_ms:g}ms",
        error_code=None if passed else ErrorCode.E5004_QC_AVSYNC_FAIL,
    )
