"""Offline MockTransport unit tests for ComfyUIClient HTTP endpoints and error mapping."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from tests.fixtures.mock_clients import build_dummy_settings

from operating.clients.base import RetryPolicy
from operating.clients.comfyui import ComfyUIClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage


def test_comfyui_health_object_info_queue_and_poll_success() -> None:
    recorded: list[tuple[str, str]] = []
    history_calls = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        recorded.append((request.method, request.url.path))
        if request.url.path == "/system_stats":
            return httpx.Response(
                200,
                json={"system": {"comfyui_version": "0.3.10"}, "devices": []},
            )
        if request.url.path == "/object_info":
            return httpx.Response(
                200,
                json={
                    "CSLoadApprovedTopic": {
                        "input": {"required": {"topic_json": ["STRING"]}},
                        "output": ["CS_TOPIC", "CS_META_CTX"],
                    }
                },
            )
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        if request.url.path == "/prompt" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert "prompt" in body
            assert body["client_id"] == "batch-001:task-001"
            return httpx.Response(200, json={"prompt_id": "prompt-abc-001", "node_errors": {}})
        if request.url.path == "/history/prompt-abc-001":
            history_calls["count"] += 1
            if history_calls["count"] == 1:
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json={
                    "prompt-abc-001": {
                        "status": {
                            "status_str": "success",
                            "completed": True,
                            "messages": [["execution_success", {"prompt_id": "prompt-abc-001"}]],
                        },
                        "outputs": {
                            "11": {
                                "package_dir": ["outputs/batch-001/task-001/publish_package"],
                                "meta_json_path": [
                                    "outputs/batch-001/task-001/publish_package/meta.json"
                                ],
                            }
                        },
                    }
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    slept: list[float] = []
    settings = build_dummy_settings()
    with ComfyUIClient(
        settings,
        transport=httpx.MockTransport(_handler),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=slept.append,
    ) as client:
        stats = client.health_check()
        assert stats["system"]["comfyui_version"] == "0.3.10"

        obj_info = client.get_object_info()
        assert "CSLoadApprovedTopic" in obj_info

        queue_info = client.get_queue()
        assert queue_info["queue_running"] == []

        prompt_id = client.submit_prompt(
            {"1": {"class_type": "CSLoadApprovedTopic", "inputs": {}}},
            client_id="batch-001:task-001",
        )
        assert prompt_id == "prompt-abc-001"

        result = client.poll_until_done(prompt_id, poll_interval=0.01, timeout=5.0)
        assert result.prompt_id == "prompt-abc-001"
        assert result.status == "completed"
        assert result.package_dir == "outputs/batch-001/task-001/publish_package"
        assert result.meta_json_path == "outputs/batch-001/task-001/publish_package/meta.json"
        assert history_calls["count"] == 2
        assert slept == [0.01]


def test_comfyui_unreachable_raises_e6005() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    settings = build_dummy_settings()
    with (
        ComfyUIClient(
            settings,
            transport=httpx.MockTransport(_handler),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=lambda _: None,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.health_check()

    assert exc_info.value.code == ErrorCode.E6005_COMFYUI_UNREACHABLE
    assert exc_info.value.retryable is True


def test_comfyui_execution_error_parses_node_stage_and_raises_e6004() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/history/prompt-err-004":
            return httpx.Response(
                200,
                json={
                    "prompt-err-004": {
                        "status": {
                            "status_str": "error",
                            "completed": True,
                            "messages": [
                                [
                                    "execution_error",
                                    {
                                        "prompt_id": "prompt-err-004",
                                        "node_id": "4",
                                        "node_type": "CSDoubaoTTS",
                                        "exception_message": (
                                            "[E3001_CLIENT_TIMEOUT][04_tts_audio] "
                                            "Doubao TTS request timed out"
                                        ),
                                        "exception_type": "OperatingError",
                                    },
                                ]
                            ],
                        },
                        "outputs": {},
                    }
                },
            )
        return httpx.Response(404, json={})

    settings = build_dummy_settings()
    with (
        ComfyUIClient(
            settings,
            transport=httpx.MockTransport(_handler),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=lambda _: None,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.poll_until_done("prompt-err-004", poll_interval=0.01, timeout=5.0)

    err = exc_info.value
    assert err.code == ErrorCode.E6004_NODE_EXEC_FAILED
    assert err.stage == PipelineStage.TTS_AUDIO
    assert err.details["node_id"] == "4"
    assert err.details["node_type"] == "CSDoubaoTTS"
    assert err.details["upstream_error_code"] == ErrorCode.E3001_CLIENT_TIMEOUT.value


def test_comfyui_submit_prompt_node_errors_raises_e6004() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            return httpx.Response(
                200,
                json={
                    "prompt_id": "prompt-bad-001",
                    "node_errors": {
                        "5": {
                            "class_type": "CSArkSeedream",
                            "errors": [{"message": "Invalid input"}],
                        }
                    },
                },
            )
        return httpx.Response(404, json={})

    with (
        ComfyUIClient(
            build_dummy_settings(),
            transport=httpx.MockTransport(_handler),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=lambda _: None,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.submit_prompt({"5": {"class_type": "CSArkSeedream", "inputs": {}}})

    assert exc_info.value.code == ErrorCode.E6004_NODE_EXEC_FAILED
    assert exc_info.value.stage == PipelineStage.VISUAL_GEN


def test_comfyui_submit_prompt_http_400_node_errors_raises_e6004() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            return httpx.Response(
                400,
                json={
                    "error": {"type": "prompt_outputs_failed_validation", "message": "Invalid"},
                    "node_errors": {
                        "5": {
                            "class_type": "CSArkSeedream",
                            "errors": [{"message": "Missing required input"}],
                        }
                    },
                },
            )
        return httpx.Response(404, json={})

    with (
        ComfyUIClient(
            build_dummy_settings(),
            transport=httpx.MockTransport(_handler),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=lambda _: None,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.submit_prompt({"5": {"class_type": "CSArkSeedream", "inputs": {}}})

    assert exc_info.value.code == ErrorCode.E6004_NODE_EXEC_FAILED
    assert exc_info.value.stage == PipelineStage.VISUAL_GEN


def test_comfyui_poll_timeout_raises_e6005() -> None:
    now_holder = {"t": 0.0}

    def _clock() -> float:
        return now_holder["t"]

    def _sleep(sec: float) -> None:
        now_holder["t"] += sec

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/history/prompt-slow":
            return httpx.Response(200, json={})
        return httpx.Response(404, json={})

    with (
        ComfyUIClient(
            build_dummy_settings(),
            transport=httpx.MockTransport(_handler),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=_sleep,
            clock_fn=_clock,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.poll_until_done("prompt-slow", poll_interval=1.0, timeout=2.5)

    assert exc_info.value.code == ErrorCode.E6005_COMFYUI_UNREACHABLE
    assert exc_info.value.retryable is True


def test_comfyui_redacts_secrets_in_execution_error() -> None:
    secret_val = "DUMMY_ARK_KEY_OFFLINE_001"
    payload: dict[str, Any] = {
        "prompt-leak": {
            "status": {
                "status_str": "error",
                "completed": True,
                "messages": [
                    [
                        "execution_error",
                        {
                            "node_id": "2",
                            "node_type": "CSArkScriptGen",
                            "exception_message": f"upstream failed with key={secret_val}",
                        },
                    ]
                ],
            },
            "outputs": {},
        }
    }

    with (
        ComfyUIClient(
            build_dummy_settings(),
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
            retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
            sleep_fn=lambda _: None,
        ) as client,
        pytest.raises(OperatingError) as exc_info,
    ):
        client.poll_until_done("prompt-leak", poll_interval=0.01, timeout=5.0)

    assert secret_val not in str(exc_info.value)
    assert secret_val not in json.dumps(exc_info.value.details)


def test_comfyui_client_bypasses_env_proxy_for_loopback_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loopback ComfyUI URLs default to trust_env=False so local HTTP proxies cannot hijack them."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7897")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7897")

    for loopback_url in (
        "http://127.0.0.1:8188",
        "http://localhost:8188",
        "http://[::1]:8188",
    ):
        with ComfyUIClient(base_url=loopback_url) as local_client:
            assert local_client.trust_env is False

    with ComfyUIClient(base_url="https://comfyui.example.com") as remote_client:
        assert remote_client.trust_env is True

    with ComfyUIClient(base_url="http://127.0.0.1:8188", trust_env=True) as explicit_client:
        assert explicit_client.trust_env is True
