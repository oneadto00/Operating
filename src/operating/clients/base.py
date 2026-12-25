"""Resilient HTTP base client with timeouts, backoff retries, concurrency cap, and redaction."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import redact_mapping, redact_text

_logger = get_logger(__name__)


class RetryPolicy(BaseModel):
    """Exponential backoff retry policy for transient external API failures."""

    model_config = ConfigDict(extra="forbid")

    max_retries: int = Field(default=3, ge=0)
    base_delay_sec: float = Field(default=0.5, ge=0.0)
    max_delay_sec: float = Field(default=8.0, ge=0.0)
    retry_status_codes: tuple[int, ...] = (429, 500, 502, 503, 504)

    def compute_delay(self, attempt: int, *, retry_after_sec: float | None = None) -> float:
        """Compute exponential backoff delay for zero-based retry attempt index."""
        exp_delay = min(self.base_delay_sec * (2**attempt), self.max_delay_sec)
        if retry_after_sec is not None and retry_after_sec > 0.0:
            return min(max(exp_delay, retry_after_sec), self.max_delay_sec)
        return exp_delay


class RateLimiter:
    """Thread-safe minimum-interval rate limiter for external API endpoints."""

    def __init__(
        self,
        max_requests_per_sec: float,
        *,
        clock_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if max_requests_per_sec <= 0.0:
            raise ValueError("max_requests_per_sec must be positive")
        self._min_interval_sec = 1.0 / max_requests_per_sec
        self._clock_fn = clock_fn or time.monotonic
        self._sleep_fn = sleep_fn or time.sleep
        self._lock = threading.Lock()
        self._next_allowed_at: float | None = None

    def acquire(self) -> None:
        """Block until the next request slot is available under the configured rate cap."""
        with self._lock:
            now = self._clock_fn()
            if self._next_allowed_at is not None and self._next_allowed_at > now:
                wait_sec = self._next_allowed_at - now
                self._sleep_fn(wait_sec)
                now = max(self._clock_fn(), self._next_allowed_at)
            self._next_allowed_at = now + self._min_interval_sec


class ClientTelemetry(BaseModel):
    """Structured per-call latency, retry, status, and unit usage telemetry."""

    model_config = ConfigDict(extra="forbid")

    stage: PipelineStage
    service: str = Field(min_length=1)
    model_id: str | None = None
    seed: int | None = None
    duration_ms: int = Field(ge=0)
    retries: int = Field(default=0, ge=0)
    status_code: int = Field(ge=100, le=599)
    usage_units: dict[str, float] = Field(default_factory=dict)


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        parsed = float(raw.strip())
    except ValueError:
        return None
    return parsed if parsed > 0.0 else None


class ResilientHttpClient:
    """Unified httpx wrapper enforcing timeouts, retries, concurrency limits, and redaction."""

    def __init__(
        self,
        *,
        service: str,
        stage: PipelineStage,
        base_url: str = "",
        timeout_sec: float = 60.0,
        connect_timeout_sec: float = 10.0,
        max_concurrency: int = 4,
        retry_policy: RetryPolicy | None = None,
        rate_limiter: RateLimiter | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        default_headers: Mapping[str, str] | None = None,
        trust_env: bool = True,
    ) -> None:
        self._service = service
        self._stage = stage
        self._retry_policy = retry_policy or RetryPolicy()
        self._rate_limiter = rate_limiter
        self._sleep_fn = sleep_fn or time.sleep
        self._timeout_sec = timeout_sec
        self._trust_env = trust_env
        self._semaphore = threading.BoundedSemaphore(max(1, max_concurrency))
        self._default_headers = dict(default_headers or {})
        self._client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_sec, connect=connect_timeout_sec),
            transport=transport,
            trust_env=trust_env,
        )

    @property
    def trust_env(self) -> bool:
        """Whether environment proxy settings are honored by the underlying httpx client."""
        return self._trust_env

    def close(self) -> None:
        """Close underlying HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> ResilientHttpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        include_default_headers: bool = True,
        accepted_statuses: frozenset[int] = frozenset(),
        model_id: str | None = None,
        seed: int | None = None,
        stage: PipelineStage | None = None,
        timeout_sec: float | None = None,
    ) -> tuple[httpx.Response, ClientTelemetry]:
        """Send an HTTP request with concurrency cap, rate limit, retries, and redaction."""
        active_stage = stage or self._stage
        merged_headers = dict(self._default_headers) if include_default_headers else {}
        if headers:
            merged_headers.update(headers)

        started = time.monotonic()
        retries = 0
        max_retries = self._retry_policy.max_retries
        effective_timeout = timeout_sec if timeout_sec is not None else self._timeout_sec

        for attempt in range(max_retries + 1):
            if self._rate_limiter is not None:
                self._rate_limiter.acquire()

            try:
                with self._semaphore:
                    response = self._client.request(
                        method=method,
                        url=path,
                        json=dict(json_body) if json_body is not None else None,
                        content=content,
                        params=dict(params) if params is not None else None,
                        headers=merged_headers,
                        timeout=effective_timeout,
                    )
            except httpx.TimeoutException as exc:
                safe_err = redact_text(str(exc))
                if attempt < max_retries:
                    delay = self._retry_policy.compute_delay(attempt)
                    retries += 1
                    _logger.warning(
                        "External request timed out (service=%s, attempt=%d, delay=%.2fs): %s",
                        self._service,
                        attempt + 1,
                        delay,
                        safe_err,
                        extra={
                            "stage": active_stage.value,
                            "error_code": ErrorCode.E3001_CLIENT_TIMEOUT.value,
                        },
                    )
                    self._sleep_fn(delay)
                    continue

                _logger.error(
                    "External request timed out after retries (service=%s, retries=%d): %s",
                    self._service,
                    retries,
                    safe_err,
                    extra={
                        "stage": active_stage.value,
                        "error_code": ErrorCode.E3001_CLIENT_TIMEOUT.value,
                    },
                )
                raise OperatingError(
                    code=ErrorCode.E3001_CLIENT_TIMEOUT,
                    stage=active_stage,
                    message=(
                        f"{self._service} request timed out after {retries} retries: {safe_err}"
                    ),
                    retryable=True,
                    details=redact_mapping(
                        {
                            "service": self._service,
                            "path": path,
                            "retries": retries,
                            "timeout_sec": effective_timeout,
                        }
                    ),
                ) from exc
            except httpx.TransportError as exc:
                safe_err = redact_text(str(exc))
                if attempt < max_retries:
                    delay = self._retry_policy.compute_delay(attempt)
                    retries += 1
                    _logger.warning(
                        "External transport error (service=%s, attempt=%d, delay=%.2fs): %s",
                        self._service,
                        attempt + 1,
                        delay,
                        safe_err,
                        extra={
                            "stage": active_stage.value,
                            "error_code": ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED.value,
                        },
                    )
                    self._sleep_fn(delay)
                    continue

                raise OperatingError(
                    code=ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED,
                    stage=active_stage,
                    message=f"{self._service} transport failed after {retries} retries: {safe_err}",
                    retryable=True,
                    details=redact_mapping(
                        {
                            "service": self._service,
                            "path": path,
                            "retries": retries,
                        }
                    ),
                ) from exc

            status = response.status_code
            if (200 <= status < 300) or (status in accepted_statuses):
                duration_ms = max(0, int((time.monotonic() - started) * 1000))
                telemetry = ClientTelemetry(
                    stage=active_stage,
                    service=self._service,
                    model_id=model_id,
                    seed=seed,
                    duration_ms=duration_ms,
                    retries=retries,
                    status_code=status,
                )
                _logger.info(
                    "External request succeeded (service=%s, status=%d, retries=%d, ms=%d)",
                    self._service,
                    status,
                    retries,
                    duration_ms,
                    extra={"stage": active_stage.value},
                )
                return response, telemetry

            excerpt = redact_text(response.text[:300])
            if status in self._retry_policy.retry_status_codes:
                retry_after = _parse_retry_after(response.headers)
                if attempt < max_retries:
                    delay = self._retry_policy.compute_delay(attempt, retry_after_sec=retry_after)
                    retries += 1
                    _logger.warning(
                        "Retryable upstream error (service=%s, status=%d, attempt=%d, delay=%.2fs)",
                        self._service,
                        status,
                        attempt + 1,
                        delay,
                        extra={
                            "stage": active_stage.value,
                            "error_code": (
                                ErrorCode.E3003_RATE_LIMITED.value
                                if status == 429
                                else ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED.value
                            ),
                        },
                    )
                    self._sleep_fn(delay)
                    continue

                err_code = (
                    ErrorCode.E3003_RATE_LIMITED
                    if status == 429
                    else ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED
                )
                _logger.error(
                    "Upstream retries exhausted (service=%s, status=%d, retries=%d): %s",
                    self._service,
                    status,
                    retries,
                    excerpt,
                    extra={
                        "stage": active_stage.value,
                        "error_code": err_code.value,
                    },
                )
                details: dict[str, Any] = {
                    "service": self._service,
                    "path": path,
                    "status_code": status,
                    "retries": retries,
                    "response_excerpt": excerpt,
                }
                if retry_after is not None:
                    details["retry_after"] = retry_after
                raise OperatingError(
                    code=err_code,
                    stage=active_stage,
                    message=(
                        f"{self._service} returned HTTP {status} after {retries} retries: {excerpt}"
                    ),
                    retryable=True,
                    details=redact_mapping(details),
                )

            # Non-retryable client or upstream error (400/401/403/404, etc.): fail fast.
            _logger.error(
                "Non-retryable external API error (service=%s, status=%d): %s",
                self._service,
                status,
                excerpt,
                extra={
                    "stage": active_stage.value,
                    "error_code": ErrorCode.E3004_EXTERNAL_API_ERROR.value,
                },
            )
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=active_stage,
                message=f"{self._service} returned non-retryable HTTP {status}: {excerpt}",
                retryable=False,
                details=redact_mapping(
                    {
                        "service": self._service,
                        "path": path,
                        "status_code": status,
                        "retries": retries,
                        "response_excerpt": excerpt,
                    }
                ),
            )

        raise OperatingError(
            code=ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED,
            stage=active_stage,
            message=f"{self._service} exhausted retries unexpectedly",
            retryable=True,
            details={"service": self._service, "path": path},
        )

    def request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        include_default_headers: bool = True,
        accepted_statuses: frozenset[int] = frozenset(),
        model_id: str | None = None,
        seed: int | None = None,
        stage: PipelineStage | None = None,
        timeout_sec: float | None = None,
    ) -> tuple[dict[str, Any], ClientTelemetry]:
        """Execute HTTP request and parse a JSON object response."""
        active_stage = stage or self._stage
        response, telemetry = self.request(
            method,
            path,
            json_body=json_body,
            content=content,
            params=params,
            headers=headers,
            include_default_headers=include_default_headers,
            accepted_statuses=accepted_statuses,
            model_id=model_id,
            seed=seed,
            stage=active_stage,
            timeout_sec=timeout_sec,
        )
        try:
            parsed = response.json()
        except ValueError as exc:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=active_stage,
                message=f"{self._service} returned invalid JSON payload",
                retryable=False,
                details=redact_mapping(
                    {
                        "service": self._service,
                        "path": path,
                        "response_excerpt": redact_text(response.text[:300]),
                    }
                ),
            ) from exc

        if not isinstance(parsed, dict):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=active_stage,
                message=f"{self._service} returned non-object JSON payload",
                retryable=False,
                details={"service": self._service, "path": path},
            )
        return parsed, telemetry
