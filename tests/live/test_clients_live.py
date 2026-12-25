"""Opt-in live integration smoke tests for external API clients (skipped by default)."""

from __future__ import annotations

import os

import pytest
from tests.fixtures.mock_clients import TINY_PNG_BYTES, build_sample_approved_topic_dict

from operating.clients import ArkClient, DoubaoTTSClient, FeishuClient, VolcVisualClient
from operating.config.settings import load_runtime_settings
from operating.core.schemas import ApprovedTopic

pytestmark = pytest.mark.live


def test_live_ark_script_smoke() -> None:
    if not os.getenv("ARK_API_KEY"):
        pytest.skip("ARK_API_KEY not configured for live smoke test")
    settings = load_runtime_settings()
    client = ArkClient(settings)
    topic = ApprovedTopic.model_validate(build_sample_approved_topic_dict())
    result = client.generate_script(
        topic=topic,
        rendered_prompt=f"请为选题《{topic.title}》生成 3 镜 JSON 脚本。",
        model_id="doubao-1-5-pro-32k-250115",
        seed=42,
    )
    assert result.script.scenes
    client.close()


def test_live_doubao_tts_smoke() -> None:
    if not os.getenv("DOUBAO_TTS_ACCESS_TOKEN") or not os.getenv("DOUBAO_TTS_APP_ID"):
        pytest.skip("DOUBAO_TTS credentials not configured for live smoke test")
    settings = load_runtime_settings()
    client = DoubaoTTSClient(settings)
    result = client.synthesize(
        text="列表推导式让循环代码更清晰。",
        voice_id="zh_female_teaching_v1",
        model_id="doubao-tts-v1-202501",
        seed=42,
    )
    assert result.audio_bytes
    client.close()


def test_live_volc_visual_smoke() -> None:
    if not os.getenv("VOLC_VISUAL_ACCESS_KEY") or not os.getenv("VOLC_VISUAL_SECRET_KEY"):
        pytest.skip("VOLC_VISUAL credentials not configured for live smoke test")
    settings = load_runtime_settings()
    client = VolcVisualClient(settings)
    result = client.process_visual(
        image_bytes=TINY_PNG_BYTES,
        model_id="volc-visual-enhance-v1-202501",
        seed=42,
        operation="safety_check",
    )
    assert result.image_bytes
    client.close()


def test_live_feishu_read_approved_topics_smoke() -> None:
    if not os.getenv("FEISHU_APP_SECRET") or not os.getenv("FEISHU_APP_ID"):
        pytest.skip("FEISHU credentials not configured for live smoke test")
    settings = load_runtime_settings()
    client = FeishuClient(settings)
    topics = client.fetch_approved_topics(limit=5)
    assert isinstance(topics, list)
    client.close()
