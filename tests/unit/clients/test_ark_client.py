"""Offline unit tests for ArkClient (LLM script, Seedream image, Seedance video)."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from tests.fixtures.mock_clients import (
    TINY_MP4_BYTES,
    TINY_PNG_BYTES,
    build_dummy_settings,
    build_sample_approved_topic_dict,
    create_ark_mock_transport,
)

from operating.clients.ark import ArkClient
from operating.clients.base import RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas import ApprovedTopic


def test_ark_generate_script_image_and_video_offline() -> None:
    recorded: list[httpx.Request] = []
    settings = build_dummy_settings()
    client = ArkClient(
        settings,
        transport=create_ark_mock_transport(recorded_requests=recorded),
        retry_policy=RetryPolicy(max_retries=1, base_delay_sec=0.0),
    )

    topic = ApprovedTopic.model_validate(build_sample_approved_topic_dict())

    script_res = client.generate_script(
        topic=topic,
        rendered_prompt="请生成 Python 列表推导式课程短视频脚本",
        model_id="doubao-1-5-pro-32k-250115",
        seed=42,
        temperature=0.2,
    )
    assert script_res.script.topic_id == "topic-001"
    assert len(script_res.script.scenes) == 3
    assert script_res.model_id == "doubao-1-5-pro-32k-250115"
    assert script_res.seed == 42
    assert script_res.prompt_tokens == 520
    assert script_res.completion_tokens == 310
    assert script_res.telemetry.stage == PipelineStage.SCRIPT_GEN
    assert script_res.telemetry.duration_ms >= 0

    img_res = client.generate_image(
        prompt="深蓝色代码教学卡片",
        model_id="doubao-seedream-3-0-t2i-250415",
        seed=108,
        width=1080,
        height=1920,
    )
    assert img_res.image_bytes == TINY_PNG_BYTES
    assert img_res.mime_type == "image/png"
    assert img_res.width == 1080
    assert img_res.height == 1920
    assert img_res.model_id == "doubao-seedream-3-0-t2i-250415"
    assert img_res.seed == 108
    assert img_res.telemetry.stage == PipelineStage.VISUAL_GEN

    vid_res = client.generate_video(
        prompt="平滑推进展示代码高亮流程",
        model_id="doubao-seedance-1-0-pro-250528",
        seed=204,
        duration_sec=5,
        reference_image_bytes=TINY_PNG_BYTES,
    )
    assert vid_res.video_bytes == TINY_MP4_BYTES
    assert vid_res.duration_sec == 5.0
    assert vid_res.model_id == "doubao-seedance-1-0-pro-250528"
    assert vid_res.seed == 204
    assert vid_res.telemetry.stage == PipelineStage.VISUAL_GEN

    # Verify explicit pinned model_id and seed in every outbound JSON request.
    # 1 chat + 1 image + 1 video POST + 1 signed TOS video GET = 4 requests.
    assert len(recorded) == 4
    script_body = json.loads(recorded[0].content.decode("utf-8"))
    image_body = json.loads(recorded[1].content.decode("utf-8"))
    video_body = json.loads(recorded[2].content.decode("utf-8"))
    assert script_body["model"] == "doubao-1-5-pro-32k-250115"
    assert script_body["seed"] == 42
    assert image_body["model"] == "doubao-seedream-3-0-t2i-250415"
    assert image_body["seed"] == 108
    assert video_body["model"] == "doubao-seedance-1-0-pro-250528"
    assert video_body["seed"] == 204
    assert isinstance(video_body["content"], list)
    assert video_body["content"][0] == {"type": "text", "text": "平滑推进展示代码高亮流程"}
    assert video_body["content"][1]["type"] == "image_url"
    assert video_body["content"][1]["role"] == "first_frame"
    assert video_body["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert recorded[3].url.host == "tos.mock.local"
    assert "authorization" not in {k.lower() for k in recorded[3].headers}


def test_ark_generate_video_supports_async_task_polling() -> None:
    recorded: list[httpx.Request] = []
    slept: list[float] = []
    client = ArkClient(
        build_dummy_settings(),
        transport=create_ark_mock_transport(recorded_requests=recorded, async_video_poll=True),
        sleep_fn=slept.append,
        poll_interval_sec=1.5,
    )
    vid_res = client.generate_video(
        prompt="教学动画",
        model_id="doubao-seedance-1-0-pro-250528",
        seed=99,
        duration_sec=5,
    )
    assert vid_res.video_bytes == TINY_MP4_BYTES
    assert len(recorded) == 4  # 1 POST + 2 GET polls + 1 TOS GET download
    assert slept == [1.5, 1.5]


def test_ark_client_defaults_poll_sleep_to_time_sleep() -> None:
    client = ArkClient(
        build_dummy_settings(),
        transport=create_ark_mock_transport(),
    )
    assert client._sleep_fn is time.sleep
    client.close()


@pytest.mark.parametrize("floating_model", ["seedream-latest", "latest", "default", "auto", ""])
def test_ark_rejects_unpinned_model_before_any_http_request(floating_model: str) -> None:
    recorded: list[httpx.Request] = []
    client = ArkClient(
        build_dummy_settings(),
        transport=create_ark_mock_transport(recorded_requests=recorded),
    )

    with pytest.raises(OperatingError) as exc_info:
        client.generate_image(
            prompt="教学卡片",
            model_id=floating_model,
            seed=42,
        )

    assert exc_info.value.code == ErrorCode.E1003_MODEL_UNPINNED
    assert recorded == []


def test_ark_missing_api_key_raises_e1001() -> None:
    settings = build_dummy_settings(ark_api_key=None)
    with pytest.raises(OperatingError) as exc_info:
        ArkClient(settings, transport=create_ark_mock_transport())

    assert exc_info.value.code == ErrorCode.E1001_ENV_MISSING
    assert "ARK_API_KEY" in str(exc_info.value)


def test_ark_malformed_script_json_raises_e3004() -> None:
    def _bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "not valid json"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = ArkClient(
        build_dummy_settings(),
        transport=httpx.MockTransport(_bad_handler),
    )
    topic = ApprovedTopic.model_validate(build_sample_approved_topic_dict())

    with pytest.raises(OperatingError) as exc_info:
        client.generate_script(
            topic=topic,
            rendered_prompt="prompt",
            model_id="doubao-1-5-pro-32k-250115",
            seed=1,
        )

    assert exc_info.value.code == ErrorCode.E3004_EXTERNAL_API_ERROR
    assert exc_info.value.stage == PipelineStage.SCRIPT_GEN
