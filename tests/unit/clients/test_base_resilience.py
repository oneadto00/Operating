"""Offline unit tests for ResilientHttpClient retries, concurrency, rate limit, and redaction."""

from __future__ import annotations

import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from operating.clients.base import RateLimiter, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import configure_logging
from operating.config.redaction import REDACTED_PLACEHOLDER, register_secrets


def test_exponential_backoff_retries_503_and_429_then_succeeds() -> None:
    attempts: list[int] = []
    sleeps: list[float] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(503, json={"error": "service unavailable"})
        if len(attempts) == 2:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(200, json={"ok": True})

    client = ResilientHttpClient(
        service="mock_service",
        stage=PipelineStage.SCRIPT_GEN,
        base_url="https://api.mock.local",
        retry_policy=RetryPolicy(max_retries=3, base_delay_sec=0.5, max_delay_sec=8.0),
        transport=httpx.MockTransport(_handler),
        sleep_fn=sleeps.append,
    )

    payload, telemetry = client.request_json(
        "POST",
        "/v1/test",
        json_body={"ping": 1},
        model_id="doubao-1-5-pro-32k-250115",
        seed=42,
    )

    assert payload == {"ok": True}
    assert telemetry.retries == 2
    assert telemetry.status_code == 200
    assert telemetry.stage == PipelineStage.SCRIPT_GEN
    assert telemetry.model_id == "doubao-1-5-pro-32k-250115"
    assert telemetry.seed == 42
    assert sleeps == [0.5, 1.0]
    client.close()


@pytest.mark.parametrize("status_code", [400, 401, 403])
def test_client_errors_fail_fast_without_retries(status_code: int) -> None:
    call_count = 0
    sleeps: list[float] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(status_code, json={"error": "bad request or auth"})

    client = ResilientHttpClient(
        service="mock_service",
        stage=PipelineStage.SCRIPT_GEN,
        base_url="https://api.mock.local",
        retry_policy=RetryPolicy(max_retries=3, base_delay_sec=0.25),
        transport=httpx.MockTransport(_handler),
        sleep_fn=sleeps.append,
    )

    with pytest.raises(OperatingError) as exc_info:
        client.request_json("GET", "/v1/protected")

    assert exc_info.value.code == ErrorCode.E3004_EXTERNAL_API_ERROR
    assert exc_info.value.stage == PipelineStage.SCRIPT_GEN
    assert exc_info.value.retryable is False
    assert call_count == 1
    assert sleeps == []
    client.close()


def test_timeout_exhaustion_raises_e3001() -> None:
    sleeps: list[float] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out reading upstream", request=request)

    client = ResilientHttpClient(
        service="mock_timeout_service",
        stage=PipelineStage.VISUAL_GEN,
        base_url="https://api.mock.local",
        timeout_sec=5.0,
        retry_policy=RetryPolicy(max_retries=2, base_delay_sec=0.5),
        transport=httpx.MockTransport(_handler),
        sleep_fn=sleeps.append,
    )

    with pytest.raises(OperatingError) as exc_info:
        client.request_json("POST", "/v1/slow", json_body={})

    assert exc_info.value.code == ErrorCode.E3001_CLIENT_TIMEOUT
    assert exc_info.value.stage == PipelineStage.VISUAL_GEN
    assert exc_info.value.retryable is True
    assert sleeps == [0.5, 1.0]
    client.close()


def test_503_retry_exhaustion_raises_e3002_and_429_raises_e3003() -> None:
    sleeps_503: list[float] = []
    client_503 = ResilientHttpClient(
        service="mock_503",
        stage=PipelineStage.TTS_AUDIO,
        base_url="https://api.mock.local",
        retry_policy=RetryPolicy(max_retries=2, base_delay_sec=0.25),
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="upstream down")),
        sleep_fn=sleeps_503.append,
    )

    with pytest.raises(OperatingError) as exc_503:
        client_503.request_json("GET", "/v1/health")
    assert exc_503.value.code == ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED
    assert exc_503.value.retryable is True
    assert sleeps_503 == [0.25, 0.5]
    client_503.close()

    sleeps_429: list[float] = []
    client_429 = ResilientHttpClient(
        service="mock_429",
        stage=PipelineStage.TOPIC_LOAD,
        base_url="https://api.mock.local",
        retry_policy=RetryPolicy(max_retries=1, base_delay_sec=0.5, max_delay_sec=4.0),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(429, headers={"Retry-After": "1.5"}, text="too many")
        ),
        sleep_fn=sleeps_429.append,
    )

    with pytest.raises(OperatingError) as exc_429:
        client_429.request_json("GET", "/v1/records")
    assert exc_429.value.code == ErrorCode.E3003_RATE_LIMITED
    assert exc_429.value.retryable is True
    assert exc_429.value.details.get("retry_after") == 1.5
    assert sleeps_429 == [1.5]
    client_429.close()


def test_concurrency_semaphore_caps_peak_in_flight() -> None:
    lock = threading.Lock()
    in_flight = 0
    peak_in_flight = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak_in_flight
        with lock:
            in_flight += 1
            if in_flight > peak_in_flight:
                peak_in_flight = in_flight
        time.sleep(0.05)
        with lock:
            in_flight -= 1
        return httpx.Response(200, json={"ok": True})

    client = ResilientHttpClient(
        service="mock_conc",
        stage=PipelineStage.VISUAL_GEN,
        base_url="https://api.mock.local",
        max_concurrency=2,
        transport=httpx.MockTransport(_handler),
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(client.request_json, "GET", f"/item/{idx}") for idx in range(6)]
        results = [fut.result() for fut in futures]

    assert len(results) == 6
    assert peak_in_flight <= 2
    client.close()


def test_rate_limiter_enforces_minimum_interval() -> None:
    current_time = [100.0]
    sleeps: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleeps.append(round(sec, 6))
        current_time[0] += sec

    limiter = RateLimiter(
        max_requests_per_sec=5.0,
        clock_fn=lambda: current_time[0],
        sleep_fn=_fake_sleep,
    )
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()

    assert sleeps == [0.2, 0.2]


def test_error_and_logs_redact_echoed_secret() -> None:
    secret_val = "DUMMY_ARK_SECRET_777"
    register_secrets([secret_val])
    stream = io.StringIO()
    configure_logging(level="DEBUG", stream=stream, secrets=[secret_val])

    def _echo_handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        return httpx.Response(
            500,
            text=f"Upstream failure echoing header: {auth} and raw {secret_val}",
        )

    client = ResilientHttpClient(
        service="ark",
        stage=PipelineStage.SCRIPT_GEN,
        base_url="https://ark.mock.local",
        retry_policy=RetryPolicy(max_retries=0),
        transport=httpx.MockTransport(_echo_handler),
        default_headers={"Authorization": f"Bearer {secret_val}"},
    )

    with pytest.raises(OperatingError) as exc_info:
        client.request_json("POST", "/chat/completions", json_body={"prompt": "hi"})

    err_dict = exc_info.value.to_dict()
    serialized_err = json.dumps(err_dict, ensure_ascii=False)
    log_output = stream.getvalue()

    assert secret_val not in str(exc_info.value)
    assert secret_val not in serialized_err
    assert secret_val not in log_output
    assert REDACTED_PLACEHOLDER in serialized_err
    client.close()
