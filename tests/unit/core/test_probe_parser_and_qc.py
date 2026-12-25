"""Unit tests for media probe parsing and 4-dimension QC rules/evaluator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.media.probe_parser import (
    BlackInterval,
    MediaProbeStats,
    parse_blackdetect_log,
    parse_ffprobe_json,
    parse_loudnorm_log,
    parse_probe_outputs,
)
from operating.core.qc.evaluator import evaluate_qc
from operating.core.qc.rules import (
    QCPolicy,
    check_av_sync,
    check_black_frames,
    check_duration,
    check_loudness,
)

QC_POLICY_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "qc_policy.schema.json"

SAMPLE_FFPROBE_JSON = json.dumps(
    {
        "streams": [
            {
                "codec_type": "video",
                "width": 1080,
                "height": 1920,
                "r_frame_rate": "30/1",
                "duration": "45.000000",
                "start_time": "0.000000",
            },
            {
                "codec_type": "audio",
                "duration": "45.030000",
                "start_time": "0.000000",
            },
        ],
        "format": {"duration": "45.030000"},
    }
)

SAMPLE_BLACKDETECT_LOG = """
[blackdetect @ 0x1234] black_start:0.0 black_end:0.1 black_duration:0.1
[blackdetect @ 0x1234] black_start:44.8 black_end:44.95 black_duration:0.15
"""

SAMPLE_LOUDNORM_LOG = """
[Parsed_loudnorm_0 @ 0x5678]
{
    "input_i" : "-16.12",
    "input_tp" : "-1.54",
    "input_lra" : "6.20",
    "input_thresh" : "-26.30"
}
"""


def _passing_stats(**overrides: object) -> MediaProbeStats:
    base: dict[str, object] = {
        "video_duration_sec": 45.0,
        "audio_duration_sec": 45.03,
        "video_start_time_sec": 0.0,
        "audio_start_time_sec": 0.0,
        "width": 1080,
        "height": 1920,
        "fps": 30.0,
        "black_intervals": [],
        "integrated_lufs": -16.0,
        "true_peak_dbtp": -1.5,
    }
    base.update(overrides)
    return MediaProbeStats(**base)  # type: ignore[arg-type]


def test_probe_parser_parses_valid_ffprobe_blackdetect_and_loudnorm() -> None:
    ff = parse_ffprobe_json(SAMPLE_FFPROBE_JSON)
    assert ff["video_duration_sec"] == pytest.approx(45.0)
    assert ff["audio_duration_sec"] == pytest.approx(45.03)
    assert ff["width"] == 1080
    assert ff["height"] == 1920
    assert ff["fps"] == pytest.approx(30.0)

    blacks = parse_blackdetect_log(SAMPLE_BLACKDETECT_LOG)
    assert len(blacks) == 2
    assert blacks[0].duration_sec == pytest.approx(0.1)
    assert blacks[1].duration_sec == pytest.approx(0.15)

    lufs, tp = parse_loudnorm_log(SAMPLE_LOUDNORM_LOG)
    assert lufs == pytest.approx(-16.12)
    assert tp == pytest.approx(-1.54)

    stats = parse_probe_outputs(SAMPLE_FFPROBE_JSON, SAMPLE_BLACKDETECT_LOG, SAMPLE_LOUDNORM_LOG)
    assert stats.width == 1080
    assert stats.integrated_lufs == pytest.approx(-16.12)
    assert len(stats.black_intervals) == 2


def test_probe_parser_raises_e4004_on_malformed_or_missing_stream() -> None:
    with pytest.raises(OperatingError) as exc_bad_json:
        parse_probe_outputs("{not-valid-json", "", SAMPLE_LOUDNORM_LOG)
    assert exc_bad_json.value.code == ErrorCode.E4004_MEDIA_PROBE_FAILED
    assert exc_bad_json.value.stage == PipelineStage.QC_CHECK

    no_video = json.dumps({"streams": [{"codec_type": "audio", "duration": "30.0"}]})
    with pytest.raises(OperatingError) as exc_no_video:
        parse_probe_outputs(no_video, "", SAMPLE_LOUDNORM_LOG)
    assert exc_no_video.value.code == ErrorCode.E4004_MEDIA_PROBE_FAILED

    with pytest.raises(OperatingError) as exc_bad_loudnorm:
        parse_loudnorm_log("no json block here")
    assert exc_bad_loudnorm.value.code == ErrorCode.E4004_MEDIA_PROBE_FAILED


def test_qc_policy_aligns_with_contract_schema() -> None:
    schema = json.loads(QC_POLICY_SCHEMA_PATH.read_text(encoding="utf-8"))
    policy = QCPolicy()
    dumped = policy.model_dump(mode="json")
    assert set(dumped.keys()) == set(schema["required"])


class TestDurationQC:
    def test_duration_pass_and_boundaries(self) -> None:
        policy = QCPolicy()
        for dur in (15.0, 45.0, 90.0):
            res = check_duration(_passing_stats(video_duration_sec=dur), policy)
            assert res.dimension == "duration"
            assert res.passed is True
            assert res.error_code is None

    def test_duration_too_short_and_too_long_fail(self) -> None:
        policy = QCPolicy()
        short_res = check_duration(_passing_stats(video_duration_sec=8.0), policy)
        assert short_res.passed is False
        assert short_res.error_code == ErrorCode.E5001_QC_DURATION_FAIL

        long_res = check_duration(_passing_stats(video_duration_sec=120.0), policy)
        assert long_res.passed is False
        assert long_res.error_code == ErrorCode.E5001_QC_DURATION_FAIL


class TestBlackFrameQC:
    def test_black_frame_pass(self) -> None:
        policy = QCPolicy()
        stats = _passing_stats(
            black_intervals=[BlackInterval(start_sec=0.0, end_sec=0.1, duration_sec=0.1)]
        )
        res = check_black_frames(stats, policy)
        assert res.dimension == "black_frame"
        assert res.passed is True
        assert res.error_code is None

    def test_black_frame_total_and_single_duration_fail(self) -> None:
        policy = QCPolicy()
        total_fail = check_black_frames(
            _passing_stats(
                black_intervals=[
                    BlackInterval(start_sec=0.0, end_sec=0.25, duration_sec=0.25),
                    BlackInterval(start_sec=10.0, end_sec=10.25, duration_sec=0.25),
                    BlackInterval(start_sec=20.0, end_sec=20.7, duration_sec=0.7),
                ]
            ),
            policy,
        )
        assert total_fail.passed is False
        assert total_fail.error_code == ErrorCode.E5002_QC_BLACKFRAME_FAIL

        single_fail = check_black_frames(
            _passing_stats(
                black_intervals=[BlackInterval(start_sec=5.0, end_sec=5.35, duration_sec=0.35)]
            ),
            policy,
        )
        assert single_fail.passed is False
        assert single_fail.error_code == ErrorCode.E5002_QC_BLACKFRAME_FAIL


class TestLoudnessQC:
    def test_loudness_pass(self) -> None:
        policy = QCPolicy()
        res = check_loudness(
            _passing_stats(integrated_lufs=-16.0, true_peak_dbtp=-1.5),
            policy,
        )
        assert res.dimension == "loudness"
        assert res.passed is True
        assert res.error_code is None

    def test_loudness_out_of_range_and_true_peak_fail(self) -> None:
        policy = QCPolicy()
        quiet_fail = check_loudness(
            _passing_stats(integrated_lufs=-25.0, true_peak_dbtp=-1.5),
            policy,
        )
        assert quiet_fail.passed is False
        assert quiet_fail.error_code == ErrorCode.E5003_QC_LOUDNESS_FAIL

        tp_fail = check_loudness(
            _passing_stats(integrated_lufs=-16.0, true_peak_dbtp=-0.2),
            policy,
        )
        assert tp_fail.passed is False
        assert tp_fail.error_code == ErrorCode.E5003_QC_LOUDNESS_FAIL


class TestAVSyncQC:
    def test_av_sync_pass(self) -> None:
        policy = QCPolicy()
        res = check_av_sync(
            _passing_stats(video_duration_sec=45.0, audio_duration_sec=45.03),
            policy,
        )
        assert res.dimension == "av_sync"
        assert res.passed is True
        assert res.error_code is None

    def test_av_sync_duration_and_start_offset_fail(self) -> None:
        policy = QCPolicy()
        dur_fail = check_av_sync(
            _passing_stats(video_duration_sec=45.0, audio_duration_sec=45.25),
            policy,
        )
        assert dur_fail.passed is False
        assert dur_fail.error_code == ErrorCode.E5004_QC_AVSYNC_FAIL

        pts_fail = check_av_sync(
            _passing_stats(video_start_time_sec=0.0, audio_start_time_sec=0.12),
            policy,
        )
        assert pts_fail.passed is False
        assert pts_fail.error_code == ErrorCode.E5004_QC_AVSYNC_FAIL


def test_evaluate_qc_reports_all_four_dimensions_without_short_circuiting() -> None:
    policy = QCPolicy()
    ok_report = evaluate_qc(_passing_stats(), policy)
    assert ok_report.passed is True
    assert len(ok_report.checks) == 4
    assert all(item.passed and item.error_code is None for item in ok_report.checks)

    all_bad_stats = _passing_stats(
        video_duration_sec=8.0,
        audio_duration_sec=8.30,
        black_intervals=[BlackInterval(start_sec=0.0, end_sec=1.2, duration_sec=1.2)],
        integrated_lufs=-25.0,
        true_peak_dbtp=-0.2,
    )
    bad_report = evaluate_qc(all_bad_stats, policy)
    assert bad_report.passed is False
    assert len(bad_report.checks) == 4
    failed_codes = {item.error_code for item in bad_report.checks if not item.passed}
    assert failed_codes == {
        ErrorCode.E5001_QC_DURATION_FAIL,
        ErrorCode.E5002_QC_BLACKFRAME_FAIL,
        ErrorCode.E5003_QC_LOUDNESS_FAIL,
        ErrorCode.E5004_QC_AVSYNC_FAIL,
    }
