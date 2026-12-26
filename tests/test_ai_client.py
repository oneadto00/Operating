"""Offline unit tests for UnifiedAIClient (Ark, SiliconFlow, Seedance) and compliance scanning."""

from __future__ import annotations

import base64
import json
from io import BytesIO

import httpx
import pytest
from PIL import Image

from operating.ai_client import AIClientError, UnifiedAIClient
from operating.config import PROVIDER_PRESETS, estimate_model_cost
from operating.offline_demo import build_offline_script, render_offline_scene_image
from operating.prompts import PromptLibrary
from operating.schemas import CourseScript, RuntimeAPIConfig, SceneItem, TopicInput


def _tiny_png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), (30, 80, 160)).save(buf, format="PNG")
    return buf.getvalue()


def test_ark_script_and_seedream_b64_and_redaction() -> None:
    secret_key = "ark-secret-demo-key-999999"
    png_b64 = base64.b64encode(_tiny_png_bytes()).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            script_payload = {
                "title": "3步掌握自动化脚本",
                "hook": "别再手动复制粘贴了！",
                "caption_summary": "Python 效率课 #AI课程",
                "scenes": [
                    {
                        "scene_index": 1,
                        "narration": "第一步准备选题参数。",
                        "visual_prompt": "简洁科技桌面",
                        "estimated_duration_sec": 5.0,
                    },
                    {
                        "scene_index": 2,
                        "narration": "第二步一键批量出片。",
                        "visual_prompt": "视频流水线界面",
                        "estimated_duration_sec": 5.0,
                    },
                ],
            }
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": f"```json\n{json.dumps(script_payload)}\n```"}}
                    ],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 300},
                },
            )
        if request.url.path.endswith("/images/generations"):
            body = json.loads(request.content.decode("utf-8"))
            # Simulate Seedream 4.x rejecting 1080x1920 and succeeding on "2K" retry.
            if body.get("size") == "1080x1920":
                return httpx.Response(400, text="unsupported size 1080x1920")
            assert body.get("size") == "2K"
            return httpx.Response(200, json={"data": [{"b64_json": png_b64}]})
        return httpx.Response(404, text=f"bad key {secret_key}")

    cfg = RuntimeAPIConfig(provider="ark", api_key=secret_key).resolved()
    topic = TopicInput(title="Python 自动化脚本入门")
    prompts = PromptLibrary()

    with UnifiedAIClient(cfg, transport=httpx.MockTransport(handler)) as client:
        script, elapsed_ms, cost = client.generate_script(
            topic, prompts.render_script_prompt(topic)
        )
        assert script.title == "3步掌握自动化脚本"
        assert len(script.scenes) == 2
        assert elapsed_ms >= 1
        assert cost >= 0.0

        img_bytes, _, img_cost = client.generate_image(
            prompt="科技风分镜",
            scene_index=1,
            total_scenes=2,
            title=topic.title,
            seed=42,
        )
        assert img_bytes.startswith(b"\x89PNG")
        assert img_cost > 0.0


def test_error_message_redacts_api_key() -> None:
    secret_key = "DUMMY_TEST_TOKEN_REDACTION_999"

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"Invalid token: {secret_key}")

    cfg = RuntimeAPIConfig(provider="siliconflow", api_key=secret_key).resolved()
    with (
        UnifiedAIClient(cfg, transport=httpx.MockTransport(handler), sleep_fn=lambda _: None) as c,
        pytest.raises(AIClientError) as exc_info,
    ):
        c.test_connection()
    assert secret_key not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_siliconflow_image_request_schema() -> None:
    seen_body: dict[str, object] = {}
    png_bytes = _tiny_png_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/images/generations"):
            seen_body.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"images": [{"url": "https://cdn.example.invalid/out.png"}]},
            )
        return httpx.Response(404)

    cfg = RuntimeAPIConfig(provider="siliconflow", api_key="sk-test-123456").resolved()
    with UnifiedAIClient(cfg, transport=httpx.MockTransport(handler)) as client:
        # Patch binary download to stay 100% offline.
        client._download_binary = lambda url, action: png_bytes  # type: ignore[method-assign]
        img, _, cost = client.generate_image(
            prompt="极简教室",
            scene_index=1,
            total_scenes=1,
            title="测试",
            seed=7,
        )
    assert seen_body["image_size"] == "720x1280"
    assert img.startswith(b"\x89PNG")
    assert cost == 0.0


def test_ark_seedance_async_polling() -> None:
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.method == "POST" and request.url.path.endswith("/contents/generations/tasks"):
            return httpx.Response(200, json={"id": "task-vid-01", "status": "queued"})
        if request.method == "GET" and request.url.path.endswith(
            "/contents/generations/tasks/task-vid-01"
        ):
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"id": "task-vid-01", "status": "running"})
            return httpx.Response(
                200,
                json={
                    "id": "task-vid-01",
                    "status": "succeeded",
                    "content": {"video_url": "https://cdn.example.invalid/vid.mp4"},
                },
            )
        return httpx.Response(404)

    cfg = RuntimeAPIConfig(
        provider="ark",
        api_key="ark-key-123456",
        visual_mode="seedance",
    ).resolved()
    with UnifiedAIClient(
        cfg,
        transport=httpx.MockTransport(handler),
        poll_interval_sec=0.0,
        sleep_fn=lambda _: None,
    ) as client:
        client._download_binary = lambda url, action: b"\x00\x00\x00\x18ftypmp42"  # type: ignore[method-assign]
        vid, _, cost = client.generate_video_seedance(
            prompt="镜头缓缓推进",
            reference_image_bytes=_tiny_png_bytes(),
            duration_sec=5,
            seed=42,
        )
    assert poll_count == 2
    assert b"ftyp" in vid
    assert cost > 0.0


def test_forbidden_word_scanner() -> None:
    prompts = PromptLibrary()
    bad_script = CourseScript(
        title="全网第一的AI课程",
        hook="3天包就业，100%学会！",
        caption_summary="测试",
        scenes=[SceneItem(scene_index=1, narration="正常讲解内容。", visual_prompt="简洁画面")],
    )
    hits = prompts.scan_forbidden_words(bad_script)
    assert "全网第一" in hits
    assert "包就业" in hits
    assert "100%学会" in hits


def test_unified_pricing_and_offline_demo_module() -> None:
    assert PROVIDER_PRESETS["ark"]["supports_video"] is True
    assert PROVIDER_PRESETS["siliconflow"]["supports_video"] is False
    assert estimate_model_cost("image", "doubao-seedream-3-0-t2i-250415") == 0.08
    assert estimate_model_cost("image", "Kwai-Kolors/Kolors") == 0.0
    assert estimate_model_cost("video", "doubao-seedance-1-0-pro-250528", 5.0) == 2.5

    topic = TopicInput(title="离线演示单元测试", scene_count=3)
    script = build_offline_script(topic)
    assert len(script.scenes) == 3
    png = render_offline_scene_image(1, 3, script.title, script.scenes[0].visual_prompt)
    assert png.startswith(b"\x89PNG")
