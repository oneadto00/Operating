"""Web Studio FastAPI endpoint tests (bootstrap, script, SSE produce, batch, zero secret leak)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from operating.config import AppSettings
from operating.pipeline import WorkflowPipeline
from operating.web.server import create_app


def _make_client(tmp_path: Path) -> TestClient:
    settings = AppSettings(
        ARK_API_KEY="DUMMY_ENV_KEY_MUST_NOT_LEAK_999",
        OUTPUT_DIR=str(tmp_path),
    )
    pipeline = WorkflowPipeline(output_root=tmp_path, settings=settings)
    app = create_app(settings=settings, pipeline=pipeline)
    return TestClient(app)


def test_index_and_bootstrap_do_not_leak_secrets(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Operating Studio" in r_home.text

    r_boot = client.get("/api/bootstrap")
    assert r_boot.status_code == 200
    body = r_boot.json()
    assert "DUMMY_ENV_KEY_MUST_NOT_LEAK_999" not in r_boot.text
    assert body["env_keys_configured"]["ark"] is True
    assert "ark" in body["presets"]
    assert "siliconflow" in body["presets"]
    assert len(body["sample_topics"]) >= 1


def test_offline_script_and_sse_produce_and_history(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    topic = {
        "title": "3分钟学会结构化提示词",
        "audience": "内容运营新人",
        "visual_style": "极简蓝色科技风格",
        "duration_seconds": 12,
        "scene_count": 2,
        "selling_points": ["模板化复用", "风格稳定"],
    }
    cfg = {"provider": "ark", "offline_demo": True, "tts_engine": "offline"}

    # Step 1: Test connection in offline mode
    r_conn = client.post("/api/test-connection", json={"config": cfg})
    assert r_conn.status_code == 200
    assert r_conn.json()["ok"] is True

    # Step 2: Generate editable script
    r_script = client.post("/api/script", json={"topic": topic, "config": cfg})
    assert r_script.status_code == 200
    script = r_script.json()["script"]
    assert len(script["scenes"]) == 2

    # User edits scene 1 narration before producing
    script["scenes"][0]["narration"] = "这是我在网页里亲自改过的新开场白！"

    # Step 3: Stream video production via SSE
    r_prod = client.post(
        "/api/produce",
        json={"topic": topic, "script": script, "config": cfg},
    )
    assert r_prod.status_code == 200
    events = [
        json.loads(line[5:].strip())
        for line in r_prod.text.splitlines()
        if line.startswith("data:")
    ]
    done_ev = next((e for e in events if e.get("stage") == "done"), None)
    assert done_ev is not None
    result = done_ev["result"]
    assert result["qc"]["passed"] is True

    # Verify generated MP4 is directly downloadable via /outputs/...
    r_vid = client.get(result["video_url"])
    assert r_vid.status_code == 200
    assert len(r_vid.content) > 10_000

    # Verify history endpoint lists the new run
    r_hist = client.get("/api/history")
    assert r_hist.status_code == 200
    assert len(r_hist.json()["items"]) == 1


def test_offline_batch_sse_endpoint(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    topics = [
        {"title": "批量测试选题一：提示词模板", "scene_count": 2, "duration_seconds": 10},
        {"title": "批量测试选题二：自动字幕合成", "scene_count": 2, "duration_seconds": 10},
    ]
    cfg = {"provider": "ark", "offline_demo": True, "tts_engine": "offline"}

    r_batch = client.post("/api/batch", json={"topics": topics, "config": cfg})
    assert r_batch.status_code == 200
    events = [
        json.loads(line[5:].strip())
        for line in r_batch.text.splitlines()
        if line.startswith("data:")
    ]
    done = next((e for e in events if e.get("type") == "batch_done"), None)
    assert done is not None
    assert done["succeeded"] == 2
    assert done["failed"] == 0

