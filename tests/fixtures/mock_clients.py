"""Deterministic offline httpx.MockTransport fixtures for external API clients."""

from __future__ import annotations

import base64
import json
import struct
import zlib
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import SecretStr

from operating.config.settings import OperatingSettings

DUMMY_SETTINGS_ENV: dict[str, str] = {
    "OPERATING_ENV": "test",
    "OPERATING_LOG_LEVEL": "INFO",
    "OPERATING_MAX_CONCURRENCY": "4",
    "OPERATING_DAILY_BUDGET_CNY": "200.0",
    "COMFYUI_BASE_URL": "http://127.0.0.1:8188",
    "COMFYUI_TIMEOUT_SECONDS": "60.0",
    "ARK_API_KEY": "DUMMY_ARK_KEY_OFFLINE_001",
    "ARK_BASE_URL": "https://ark.mock.local/api/v3",
    "DOUBAO_TTS_APP_ID": "DUMMY_DOUBAO_APP_001",
    "DOUBAO_TTS_ACCESS_TOKEN": "DUMMY_DOUBAO_TOKEN_OFFLINE_001",
    "DOUBAO_TTS_CLUSTER": "volcano_tts",
    "VOLC_VISUAL_ACCESS_KEY": "DUMMY_VOLC_AK_OFFLINE_001",
    "VOLC_VISUAL_SECRET_KEY": "DUMMY_VOLC_SK_OFFLINE_001",
    "VOLC_VISUAL_REGION": "cn-north-1",
    "FEISHU_APP_ID": "DUMMY_FEISHU_APP_001",
    "FEISHU_APP_SECRET": "DUMMY_FEISHU_SECRET_OFFLINE_001",
    "FEISHU_BITABLE_APP_TOKEN": "DUMMY_BITABLE_APP_TOKEN",
    "FEISHU_TOPICS_TABLE_ID": "tbl_topics_offline",
    "FEISHU_REVIEWS_TABLE_ID": "tbl_reviews_offline",
}


def _build_tiny_png() -> bytes:
    """Build a valid 1x1 RGB PNG byte sequence without external imaging packages."""

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00\x20\x80\xe0"
    idat = zlib.compress(raw_scanline)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    )


def _build_tiny_wav(num_samples: int = 800, sample_rate: int = 16000) -> bytes:
    """Build a valid 16-bit mono PCM WAV byte sequence."""
    data_bytes = b"\x00\x00" * num_samples
    byte_rate = sample_rate * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data_bytes),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        byte_rate,
        2,
        16,
        b"data",
        len(data_bytes),
    )
    return header + data_bytes


TINY_PNG_BYTES: bytes = _build_tiny_png()
TINY_WAV_BYTES: bytes = _build_tiny_wav()
# Minimal deterministic MP4 container header bytes (ftyp + free box) for offline mock assertions.
TINY_MP4_BYTES: bytes = (
    b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
    b"\x00\x00\x00\x08free"
    b"\x00\x00\x00\x10mdat\x00\x01\x02\x03\x04\x05\x06\x07"
)


def build_dummy_settings(**overrides: Any) -> OperatingSettings:
    """Construct an offline OperatingSettings instance populated with DUMMY_* values."""
    base: dict[str, Any] = {
        "operating_env": "test",
        "operating_log_level": "INFO",
        "operating_max_concurrency": 4,
        "operating_daily_budget_cny": 200.0,
        "comfyui_base_url": "http://127.0.0.1:8188",
        "comfyui_timeout_seconds": 60.0,
        "ark_api_key": SecretStr("DUMMY_ARK_KEY_OFFLINE_001"),
        "ark_base_url": "https://ark.mock.local/api/v3",
        "doubao_tts_app_id": "DUMMY_DOUBAO_APP_001",
        "doubao_tts_access_token": SecretStr("DUMMY_DOUBAO_TOKEN_OFFLINE_001"),
        "doubao_tts_cluster": "volcano_tts",
        "volc_visual_access_key": SecretStr("DUMMY_VOLC_AK_OFFLINE_001"),
        "volc_visual_secret_key": SecretStr("DUMMY_VOLC_SK_OFFLINE_001"),
        "volc_visual_region": "cn-north-1",
        "feishu_app_id": "DUMMY_FEISHU_APP_001",
        "feishu_app_secret": SecretStr("DUMMY_FEISHU_SECRET_OFFLINE_001"),
        "feishu_bitable_app_token": "DUMMY_BITABLE_APP_TOKEN",
        "feishu_topics_table_id": "tbl_topics_offline",
        "feishu_reviews_table_id": "tbl_reviews_offline",
    }
    base.update(overrides)
    return OperatingSettings.model_validate(base)


def build_sample_approved_topic_dict(
    *,
    topic_id: str = "topic-001",
    title: str = "三步拆解 Python 列表推导式",
) -> dict[str, Any]:
    """Return a compliant, human-approved topic dictionary matching ApprovedTopic."""
    return {
        "topic_id": topic_id,
        "title": title,
        "target_audience": "Python 初学者",
        "target_duration_sec": 45,
        "visual_style": "简洁扁平教学卡片风",
        "approval_status": "approved",
        "approved_by": "editor_zhang",
        "approved_at": "2026-12-25T10:00:00Z",
        "course_facts": [
            {
                "fact_id": "fact-01",
                "source_doc": "python_basics_ch3.md",
                "statement": "列表推导式可在 1 行内完成遍历与条件过滤，代码更清晰易读。",
                "keywords": ["列表推导式", "遍历", "条件过滤"],
            },
            {
                "fact_id": "fact-02",
                "source_doc": "python_basics_ch3.md",
                "statement": "当嵌套超过 2 层时建议改写为常规 for 循环以保证可读性。",
                "keywords": ["嵌套", "for 循环", "可读性"],
            },
        ],
    }


def build_sample_course_script_dict(
    *,
    topic_id: str = "topic-001",
    title: str = "三步拆解 Python 列表推导式",
) -> dict[str, Any]:
    """Return a compliant CourseScript dictionary aligned with build_sample_approved_topic_dict."""
    return {
        "topic_id": topic_id,
        "title": title,
        "hook": "写循环总觉得冗长？第一步看懂列表推导式的核心结构。",
        "scenes": [
            {
                "scene_index": 1,
                "narration": "列表推导式可在 1 行内完成遍历与条件过滤，让代码结构清晰直观。",
                "visual_prompt": "深蓝色代码卡片展示常规循环对比列表推导式语法高亮",
                "estimated_duration_sec": 15.0,
                "media_type": "image",
            },
            {
                "scene_index": 2,
                "narration": "先写表达式，再写 for 遍历，最后补充 if 条件过滤即可完成筛选。",
                "visual_prompt": "三段式结构箭头拆解表达式、遍历和条件子句",
                "estimated_duration_sec": 15.0,
                "media_type": "video",
            },
            {
                "scene_index": 3,
                "narration": "记住边界原则：嵌套超过 2 层时请改写为常规 for 循环以保证可读性。",
                "visual_prompt": "清晰教学提示卡片对比清晰单层写法与多层嵌套写法",
                "estimated_duration_sec": 15.0,
                "media_type": "image",
            },
        ],
        "fact_claims": [
            {
                "fact_id": "fact-01",
                "claim_text": "列表推导式可在 1 行内完成遍历与条件过滤。",
            },
            {
                "fact_id": "fact-02",
                "claim_text": "嵌套超过 2 层时建议改写为常规 for 循环保持可读性。",
            },
        ],
        "caption_summary": "3步掌握 Python 列表推导式语法与嵌套边界原则。",
    }


def create_ark_mock_transport(
    *,
    script_payload: dict[str, Any] | None = None,
    recorded_requests: list[httpx.Request] | None = None,
    async_video_poll: bool = False,
    custom_handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """Create a deterministic httpx.MockTransport for Ark LLM, Seedream, and Seedance."""
    poll_counter = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        if recorded_requests is not None:
            recorded_requests.append(request)
        if custom_handler is not None:
            return custom_handler(request)

        path = request.url.path
        if path.endswith("/chat/completions"):
            payload = script_payload or build_sample_course_script_dict()
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-offline-001",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(payload, ensure_ascii=False),
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 520,
                        "completion_tokens": 310,
                    },
                },
            )

        if path.endswith("/images/generations"):
            body = json.loads(request.content.decode("utf-8"))
            size_str = str(body.get("size", "1080x1920"))
            width_s, height_s = size_str.split("x", 1)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "b64_json": base64.b64encode(TINY_PNG_BYTES).decode("ascii"),
                            "mime_type": "image/png",
                            "width": int(width_s),
                            "height": int(height_s),
                        }
                    ]
                },
            )

        if path.endswith("/contents/generations/tasks") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body.get("content"), list) and body["content"]
            duration = float(body.get("duration", 5))
            if async_video_poll:
                return httpx.Response(
                    200,
                    json={"id": "cgt-offline-001", "status": "running", "duration": duration},
                )
            return httpx.Response(
                200,
                json={
                    "id": "cgt-offline-001",
                    "status": "succeeded",
                    "duration": duration,
                    "content": {
                        "video_url": (
                            "https://tos.mock.local/seedance/cgt-offline-001.mp4"
                            "?X-Tos-Signature=offline"
                        )
                    },
                },
            )

        if "/contents/generations/tasks/" in path and request.method == "GET":
            poll_counter["count"] += 1
            if poll_counter["count"] < 2:
                return httpx.Response(200, json={"id": "cgt-offline-001", "status": "running"})
            return httpx.Response(
                200,
                json={
                    "id": "cgt-offline-001",
                    "status": "succeeded",
                    "duration": 5.0,
                    "content": {
                        "video_url": (
                            "https://tos.mock.local/seedance/cgt-offline-001.mp4"
                            "?X-Tos-Signature=offline"
                        )
                    },
                },
            )

        if request.url.host == "tos.mock.local" and request.method == "GET":
            # Signed TOS download URLs must never receive Ark auth headers.
            assert "authorization" not in {k.lower() for k in request.headers}
            return httpx.Response(
                200,
                content=TINY_MP4_BYTES,
                headers={"Content-Type": "video/mp4"},
            )

        return httpx.Response(404, json={"error": f"Unknown Ark path: {path}"})

    return httpx.MockTransport(_handler)


def create_doubao_tts_mock_transport(
    *,
    recorded_requests: list[httpx.Request] | None = None,
    custom_handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """Create a deterministic httpx.MockTransport matching Doubao OpenSpeech TTS v1."""

    def _handler(request: httpx.Request) -> httpx.Response:
        if recorded_requests is not None:
            recorded_requests.append(request)
        if custom_handler is not None:
            return custom_handler(request)

        body = json.loads(request.content.decode("utf-8"))
        req_obj = body.get("request", {})
        frontend_payload = {
            "words": [
                {
                    "text": "列表推导式可在 1 行内完成遍历与条件过滤，",
                    "start_time": 0.0,
                    "end_time": 10.0,
                },
                {"text": "让代码结构清晰直观。", "start_time": 10.0, "end_time": 15.0},
                {
                    "text": "先写表达式，再写 for 遍历，最后补充 if 条件过滤即可完成筛选。",
                    "start_time": 15.0,
                    "end_time": 30.0,
                },
                {
                    "text": "嵌套超过 2 层时请改写为常规 for 循环以保证可读性。",
                    "start_time": 30.0,
                    "end_time": 45.0,
                },
            ]
        }
        return httpx.Response(
            200,
            json={
                "reqid": str(req_obj.get("reqid", "req-offline-001")),
                "code": 3000,
                "message": "Success",
                "data": base64.b64encode(TINY_WAV_BYTES).decode("ascii"),
                "addition": {
                    "duration": "45000",
                    "frontend": json.dumps(frontend_payload, ensure_ascii=False),
                },
            },
        )

    return httpx.MockTransport(_handler)


def create_volc_visual_mock_transport(
    *,
    recorded_requests: list[httpx.Request] | None = None,
    custom_handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """Create a deterministic httpx.MockTransport matching Volcengine CVProcess V4 API."""

    def _handler(request: httpx.Request) -> httpx.Response:
        if recorded_requests is not None:
            recorded_requests.append(request)
        if custom_handler is not None:
            return custom_handler(request)

        return httpx.Response(
            200,
            json={
                "code": 10000,
                "message": "Success",
                "data": {
                    "safe": True,
                    "binary_data_base64": [base64.b64encode(TINY_PNG_BYTES).decode("ascii")],
                },
            },
        )

    return httpx.MockTransport(_handler)


def create_feishu_mock_transport(
    *,
    recorded_requests: list[httpx.Request] | None = None,
    token_call_counter: list[int] | None = None,
    custom_handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """Create a deterministic httpx.MockTransport for Feishu Open API Bitable operations."""

    def _handler(request: httpx.Request) -> httpx.Response:
        if recorded_requests is not None:
            recorded_requests.append(request)
        if custom_handler is not None:
            return custom_handler(request)

        path = request.url.path
        if path.endswith("/auth/v3/tenant_access_token/internal"):
            if token_call_counter is not None:
                token_call_counter.append(1)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "ok",
                    "tenant_access_token": "DUMMY_FEISHU_TENANT_TOKEN_001",
                    "expire": 7200,
                },
            )

        if "/bitable/v1/apps/" in path and "/records" in path and request.method == "GET":
            approved_1 = build_sample_approved_topic_dict(
                topic_id="topic-001",
                title="三步拆解 Python 列表推导式",
            )
            approved_2 = build_sample_approved_topic_dict(
                topic_id="topic-002",
                title="字典推导式与默认值处理技巧",
            )
            draft_topic = build_sample_approved_topic_dict(
                topic_id="topic-draft-003",
                title="尚未审核的草稿选题",
            )
            draft_topic["approval_status"] = "draft"
            draft_topic["approved_by"] = ""
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "success",
                    "data": {
                        "items": [
                            {"record_id": "rec_001", "fields": approved_1},
                            {"record_id": "rec_002", "fields": draft_topic},
                            {"record_id": "rec_003", "fields": approved_2},
                        ]
                    },
                },
            )

        if "/bitable/v1/apps/" in path and "/records/" in path and request.method == "PUT":
            record_id = path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "success",
                    "data": {"record": {"record_id": record_id}},
                },
            )

        return httpx.Response(404, json={"code": 404, "msg": f"Unknown Feishu path: {path}"})

    return httpx.MockTransport(_handler)
