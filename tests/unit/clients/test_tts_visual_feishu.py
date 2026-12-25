"""Offline unit tests for DoubaoTTSClient, VolcVisualClient, and FeishuClient."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import httpx
import pytest
from tests.fixtures.mock_clients import (
    TINY_PNG_BYTES,
    TINY_WAV_BYTES,
    build_dummy_settings,
    create_doubao_tts_mock_transport,
    create_feishu_mock_transport,
    create_volc_visual_mock_transport,
)

from operating.clients.doubao_tts import DoubaoTTSClient
from operating.clients.feishu import FeishuClient, FeishuReviewUpdate
from operating.clients.volc_visual import VolcVisualClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas import ApprovedTopic, RejectionReasonTag, RejectionRecord


def test_doubao_tts_synthesize_returns_audio_segments_and_usage() -> None:
    recorded: list[httpx.Request] = []
    client = DoubaoTTSClient(
        build_dummy_settings(),
        transport=create_doubao_tts_mock_transport(recorded_requests=recorded),
    )
    narration = "列表推导式可在 1 行内完成遍历与条件过滤。"

    result = client.synthesize(
        text=narration,
        voice_id="zh_female_teaching_v1",
        model_id="doubao-tts-v1-202501",
        seed=42,
        speed=1.05,
    )

    assert result.audio_bytes == TINY_WAV_BYTES
    assert result.audio_format == "wav"
    assert result.duration_sec == 45.0
    assert len(result.segments) == 3
    assert result.segments[0].index == 1
    assert result.segments[0].start_sec == 0.0
    assert result.segments[-1].end_sec == 45.0
    assert result.char_count == len(narration)
    assert result.model_id == "doubao-tts-v1-202501"
    assert result.seed == 42
    assert result.telemetry.stage == PipelineStage.TTS_AUDIO
    assert len(recorded) == 1
    body = json.loads(recorded[0].content.decode("utf-8"))
    assert body["app"]["appid"] == "DUMMY_DOUBAO_APP_001"
    assert body["app"]["token"] == "DUMMY_DOUBAO_TOKEN_OFFLINE_001"
    assert body["user"]["uid"]
    assert body["request"]["reqid"]
    assert body["request"]["operation"] == "query"
    assert body["request"]["with_frontend"] == 1
    assert body["request"]["frontend_type"] == "unitTson"


def test_doubao_tts_rejects_non_3000_business_code() -> None:
    client = DoubaoTTSClient(
        build_dummy_settings(),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"code": 3001, "message": "invalid parameter"})
        ),
    )
    with pytest.raises(OperatingError) as exc_info:
        client.synthesize(
            text="hello",
            voice_id="zh_female_teaching_v1",
            model_id="doubao-tts-v1-202501",
            seed=1,
        )
    assert exc_info.value.code == ErrorCode.E3004_EXTERNAL_API_ERROR


def test_doubao_tts_rejects_unpinned_model_and_missing_env() -> None:
    client = DoubaoTTSClient(
        build_dummy_settings(),
        transport=create_doubao_tts_mock_transport(),
    )
    with pytest.raises(OperatingError) as unpinned_exc:
        client.synthesize(
            text="hello",
            voice_id="zh_female_teaching_v1",
            model_id="tts-latest",
            seed=1,
        )
    assert unpinned_exc.value.code == ErrorCode.E1003_MODEL_UNPINNED

    with pytest.raises(OperatingError) as env_exc:
        DoubaoTTSClient(
            build_dummy_settings(doubao_tts_access_token=None),
            transport=create_doubao_tts_mock_transport(),
        )
    assert env_exc.value.code == ErrorCode.E1001_ENV_MISSING


def test_volc_visual_process_returns_bytes_and_validates_model() -> None:
    recorded: list[httpx.Request] = []
    client = VolcVisualClient(
        build_dummy_settings(),
        transport=create_volc_visual_mock_transport(recorded_requests=recorded),
    )

    result = client.process_visual(
        image_bytes=TINY_PNG_BYTES,
        model_id="volc-visual-enhance-v1-202501",
        seed=77,
        operation="enhance",
        params={"strength": 0.6},
    )

    assert result.image_bytes == TINY_PNG_BYTES
    assert result.operation == "enhance"
    assert result.model_id == "volc-visual-enhance-v1-202501"
    assert result.seed == 77
    assert result.telemetry.stage == PipelineStage.VISUAL_GEN
    assert len(recorded) == 1
    req = recorded[0]
    assert req.url.params["Action"] == "CVProcess"
    assert req.url.params["Version"] == "2022-08-31"
    assert req.headers["x-content-sha256"] == hashlib.sha256(req.content).hexdigest()
    assert req.headers["x-date"].endswith("Z") and "T" in req.headers["x-date"]
    auth_header = req.headers["authorization"]
    assert auth_header.startswith("HMAC-SHA256 Credential=DUMMY_VOLC_AK_OFFLINE_001/")
    assert "/cn-north-1/cv/request, SignedHeaders=content-type;host;x-content-sha256;x-date," in (
        auth_header
    )
    assert "Signature=" in auth_header
    body = json.loads(req.content.decode("utf-8"))
    assert body["req_key"]
    assert isinstance(body["binary_data_base64"], list) and body["binary_data_base64"]

    with pytest.raises(OperatingError) as exc_info:
        client.process_visual(
            image_bytes=TINY_PNG_BYTES,
            model_id="visual-latest",
            seed=77,
            operation="safety_check",
        )
    assert exc_info.value.code == ErrorCode.E1003_MODEL_UNPINNED


def test_feishu_filters_unapproved_topics_caches_token_and_rate_limits() -> None:
    recorded: list[httpx.Request] = []
    token_calls: list[int] = []
    current_clock = [1000.0]
    sleeps: list[float] = []

    def _sleep(sec: float) -> None:
        sleeps.append(round(sec, 6))
        current_clock[0] += sec

    client = FeishuClient(
        build_dummy_settings(),
        max_requests_per_sec=5.0,
        transport=create_feishu_mock_transport(
            recorded_requests=recorded,
            token_call_counter=token_calls,
        ),
        clock_fn=lambda: current_clock[0],
        sleep_fn=_sleep,
    )

    topics = client.fetch_approved_topics(limit=20)
    assert len(topics) == 2
    assert all(isinstance(t, ApprovedTopic) for t in topics)
    assert [t.topic_id for t in topics] == ["topic-001", "topic-002"]
    assert len(token_calls) == 1

    rejection = RejectionRecord(
        task_id="task-001",
        reviewer_id="reviewer_li",
        reviewed_at=datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC),
        tags=[RejectionReasonTag.SUBTITLE_SYNC],
        comment="字幕第 2 句节奏偏快，建议调整切分",
    )
    sync_result = client.write_review_result(
        FeishuReviewUpdate(
            record_id="rec_001",
            task_id="task-001",
            review_status="rejected",
            meta_summary="qc=pass, cost=1.12 CNY",
            rejection_record=rejection,
        )
    )
    assert sync_result.updated is True
    assert sync_result.record_id == "rec_001"
    # Second API call reused cached tenant token without re-authenticating.
    assert len(token_calls) == 1
    # Rate limiter enforced minimum 0.2s spacing between consecutive Feishu API calls.
    assert len(sleeps) >= 2
    assert all(delay == 0.2 for delay in sleeps)


def test_feishu_rejected_update_without_rejection_record_raises_e8004() -> None:
    client = FeishuClient(
        build_dummy_settings(),
        transport=create_feishu_mock_transport(),
        sleep_fn=lambda _: None,
    )

    with pytest.raises(OperatingError) as exc_info:
        client.write_review_result(
            FeishuReviewUpdate(
                record_id="rec_001",
                task_id="task-001",
                review_status="rejected",
                meta_summary="missing rejection tags",
                rejection_record=None,
            )
        )

    assert exc_info.value.code == ErrorCode.E8004_REJECTION_TAG_REQUIRED


def test_feishu_missing_credentials_raises_e1001() -> None:
    with pytest.raises(OperatingError) as exc_info:
        FeishuClient(
            build_dummy_settings(feishu_app_secret=None),
            transport=create_feishu_mock_transport(),
        )
    assert exc_info.value.code == ErrorCode.E1001_ENV_MISSING
