"""ComfyUI HTTP API client using ResilientHttpClient without importing ComfyUI modules."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from operating.clients.base import ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import redact_mapping, redact_text, register_secrets
from operating.config.settings import OperatingSettings

_logger = get_logger(__name__)

_NODE_TYPE_TO_STAGE: dict[str, PipelineStage] = {
    "CSLoadApprovedTopic": PipelineStage.TOPIC_LOAD,
    "CSArkScriptGen": PipelineStage.SCRIPT_GEN,
    "CSComplianceGate": PipelineStage.COMPLIANCE_CHECK,
    "CSDoubaoTTS": PipelineStage.TTS_AUDIO,
    "CSArkSeedream": PipelineStage.VISUAL_GEN,
    "CSVolcVisualProcess": PipelineStage.VISUAL_GEN,
    "CSArkSeedance": PipelineStage.VISUAL_GEN,
    "CSSubtitleGenerate": PipelineStage.SUBTITLE_ASSEMBLY,
    "CSFFmpegAssemble": PipelineStage.SUBTITLE_ASSEMBLY,
    "CSQualityCheck": PipelineStage.QC_CHECK,
    "CSBuildPublishPackage": PipelineStage.PUBLISH_PACKAGE,
}

_NODE_ID_TO_STAGE: dict[str, PipelineStage] = {
    "1": PipelineStage.TOPIC_LOAD,
    "2": PipelineStage.SCRIPT_GEN,
    "3": PipelineStage.COMPLIANCE_CHECK,
    "4": PipelineStage.TTS_AUDIO,
    "5": PipelineStage.VISUAL_GEN,
    "6": PipelineStage.VISUAL_GEN,
    "7": PipelineStage.VISUAL_GEN,
    "8": PipelineStage.SUBTITLE_ASSEMBLY,
    "9": PipelineStage.SUBTITLE_ASSEMBLY,
    "10": PipelineStage.QC_CHECK,
    "11": PipelineStage.PUBLISH_PACKAGE,
}

_STAGE_VALUES: set[str] = {stage.value for stage in PipelineStage}
_STAGE_PATTERN = re.compile(r"\[(\d{2}_[a-z_]+)\]")
_ERROR_CODE_PATTERN = re.compile(r"\b(E[1-8]\d{3}_[A-Z0-9_]+)\b")
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def resolve_node_stage(
    *,
    node_id: str | None = None,
    node_type: str | None = None,
    exception_message: str = "",
) -> PipelineStage:
    """Resolve canonical PipelineStage from node type, node ID, or structured exception message."""
    for match in _STAGE_PATTERN.finditer(exception_message):
        candidate = match.group(1)
        if candidate in _STAGE_VALUES:
            return PipelineStage(candidate)
    if node_type and node_type in _NODE_TYPE_TO_STAGE:
        return _NODE_TYPE_TO_STAGE[node_type]
    if node_id and str(node_id) in _NODE_ID_TO_STAGE:
        return _NODE_ID_TO_STAGE[str(node_id)]
    return PipelineStage.TOPIC_LOAD


def _extract_upstream_error_code(message: str) -> str | None:
    match = _ERROR_CODE_PATTERN.search(message)
    return match.group(1) if match is not None else None


def _extract_first_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list) and value and isinstance(value[0], str) and value[0].strip():
        return value[0].strip()
    return None


def _extract_package_paths(outputs: Mapping[str, Any]) -> tuple[str | None, str | None]:
    package_dir: str | None = None
    meta_json_path: str | None = None
    for node_out in outputs.values():
        if isinstance(node_out, Mapping):
            if package_dir is None:
                package_dir = _extract_first_string(node_out.get("package_dir"))
            if meta_json_path is None:
                meta_json_path = _extract_first_string(node_out.get("meta_json_path"))
    return package_dir, meta_json_path


class ComfyUIExecutionResult(BaseModel):
    """Structured result returned after a ComfyUI workflow prompt finishes execution."""

    model_config = ConfigDict(extra="forbid")

    prompt_id: str = Field(min_length=1)
    status: Literal["completed", "error"]
    outputs: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = Field(default=0, ge=0)
    package_dir: str | None = None
    meta_json_path: str | None = None


class ComfyUIClient:
    """Thin REST client driving ComfyUI workflows solely over HTTP API endpoints."""

    def __init__(
        self,
        settings: OperatingSettings | None = None,
        *,
        base_url: str | None = None,
        poll_timeout_sec: float | None = None,
        request_timeout_sec: float = 15.0,
        max_concurrency: int | None = None,
        retry_policy: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
        trust_env: bool | None = None,
    ) -> None:
        if settings is not None:
            register_secrets(settings.all_secret_values())

        resolved_url = (
            base_url
            if base_url is not None
            else (settings.comfyui_base_url if settings is not None else "http://127.0.0.1:8188")
        )
        self._base_url = resolved_url.rstrip("/")
        resolved_trust_env = (
            trust_env if trust_env is not None else (not _is_loopback_url(self._base_url))
        )
        self._poll_timeout_sec = (
            poll_timeout_sec
            if poll_timeout_sec is not None
            else (settings.comfyui_timeout_seconds if settings is not None else 300.0)
        )
        resolved_concurrency = (
            max_concurrency
            if max_concurrency is not None
            else (settings.operating_max_concurrency if settings is not None else 4)
        )
        self._sleep_fn = sleep_fn or time.sleep
        self._clock_fn = clock_fn or time.monotonic
        self._http = ResilientHttpClient(
            service="comfyui_http_api",
            stage=PipelineStage.TOPIC_LOAD,
            base_url=self._base_url,
            timeout_sec=request_timeout_sec,
            connect_timeout_sec=min(request_timeout_sec, 10.0),
            max_concurrency=resolved_concurrency,
            retry_policy=retry_policy or RetryPolicy(max_retries=2, base_delay_sec=0.25),
            transport=transport,
            sleep_fn=self._sleep_fn,
            default_headers={"Content-Type": "application/json"},
            trust_env=resolved_trust_env,
        )

    @property
    def base_url(self) -> str:
        """Configured ComfyUI HTTP API base URL."""
        return self._base_url

    @property
    def trust_env(self) -> bool:
        """Whether environment proxy variables are honored for this ComfyUI endpoint."""
        return self._http.trust_env

    def close(self) -> None:
        """Close underlying HTTP connection pool."""
        self._http.close()

    def __enter__(self) -> ComfyUIClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        accepted_statuses: frozenset[int] = frozenset(),
    ) -> dict[str, Any]:
        try:
            payload, _ = self._http.request_json(
                method,
                path,
                json_body=json_body,
                accepted_statuses=accepted_statuses,
                stage=PipelineStage.TOPIC_LOAD,
            )
            return payload
        except OperatingError as exc:
            if exc.code in {
                ErrorCode.E3001_CLIENT_TIMEOUT,
                ErrorCode.E3002_CLIENT_RETRY_EXHAUSTED,
                ErrorCode.E3003_RATE_LIMITED,
                ErrorCode.E3004_EXTERNAL_API_ERROR,
            }:
                raise OperatingError(
                    code=ErrorCode.E6005_COMFYUI_UNREACHABLE,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=(
                        f"ComfyUI HTTP API unreachable at {self._base_url}{path}: {exc.message}"
                    ),
                    retryable=True,
                    details=redact_mapping(
                        {
                            "base_url": self._base_url,
                            "path": path,
                            "upstream_code": exc.code.value,
                        }
                    ),
                ) from exc
            raise

    def health_check(self) -> dict[str, Any]:
        """Verify ComfyUI liveness via GET /system_stats."""
        return self._request_json("GET", "/system_stats")

    def get_object_info(self) -> dict[str, Any]:
        """Fetch registered node definitions via GET /object_info."""
        return self._request_json("GET", "/object_info")

    def get_queue(self) -> dict[str, Any]:
        """Inspect running and pending queue state via GET /queue."""
        return self._request_json("GET", "/queue")

    def submit_prompt(
        self,
        workflow: Mapping[str, Any],
        *,
        client_id: str | None = None,
    ) -> str:
        """Submit an API-format workflow JSON via POST /prompt and return prompt_id."""
        payload = self._request_json(
            "POST",
            "/prompt",
            json_body={
                "prompt": dict(workflow),
                "client_id": client_id or "operating-batch",
            },
            accepted_statuses=frozenset({400}),
        )
        node_errors = payload.get("node_errors")
        if isinstance(node_errors, Mapping) and node_errors:
            first_node_id = str(next(iter(node_errors.keys())))
            first_err = node_errors[first_node_id]
            node_type = (
                str(first_err.get("class_type"))
                if isinstance(first_err, Mapping) and first_err.get("class_type")
                else None
            )
            if node_type is None and first_node_id in workflow:
                wf_node = workflow[first_node_id]
                if isinstance(wf_node, Mapping) and wf_node.get("class_type"):
                    node_type = str(wf_node["class_type"])
            stage = resolve_node_stage(node_id=first_node_id, node_type=node_type)
            raise OperatingError(
                code=ErrorCode.E6004_NODE_EXEC_FAILED,
                stage=stage,
                message=f"ComfyUI rejected prompt with node_errors on node '{first_node_id}'",
                retryable=False,
                details=redact_mapping(
                    {
                        "node_id": first_node_id,
                        "node_type": node_type,
                        "node_errors": dict(node_errors),
                    }
                ),
            )

        prompt_error = payload.get("error")
        if prompt_error:
            err_msg = (
                str(prompt_error.get("message", prompt_error))
                if isinstance(prompt_error, Mapping)
                else str(prompt_error)
            )
            raise OperatingError(
                code=ErrorCode.E6004_NODE_EXEC_FAILED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"ComfyUI rejected prompt: {redact_text(err_msg)}",
                retryable=False,
                details=redact_mapping({"error": prompt_error}),
            )

        prompt_id = payload.get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id.strip():
            raise OperatingError(
                code=ErrorCode.E6005_COMFYUI_UNREACHABLE,
                stage=PipelineStage.TOPIC_LOAD,
                message="ComfyUI /prompt response missing valid 'prompt_id'",
                retryable=True,
                details={"base_url": self._base_url},
            )
        return prompt_id.strip()

    def get_history(self, prompt_id: str) -> dict[str, Any] | None:
        """Query GET /history/{prompt_id} and return the prompt entry if present."""
        payload = self._request_json("GET", f"/history/{prompt_id}")
        entry = payload.get(prompt_id)
        if isinstance(entry, dict):
            return entry
        return None

    def _raise_if_execution_error(
        self,
        prompt_id: str,
        entry: Mapping[str, Any],
        workflow: Mapping[str, Any] | None,
    ) -> None:
        status = entry.get("status")
        if not isinstance(status, Mapping):
            return
        status_str = str(status.get("status_str", "")).lower()
        messages = status.get("messages")
        exec_error_payload: Mapping[str, Any] | None = None
        if isinstance(messages, list):
            for msg in messages:
                if (
                    isinstance(msg, list)
                    and len(msg) >= 2
                    and msg[0] == "execution_error"
                    and isinstance(msg[1], Mapping)
                ):
                    exec_error_payload = msg[1]
                    break

        if status_str != "error" and exec_error_payload is None:
            return

        node_id = (
            str(exec_error_payload["node_id"])
            if exec_error_payload and exec_error_payload.get("node_id") is not None
            else None
        )
        node_type = (
            str(exec_error_payload["node_type"])
            if exec_error_payload and exec_error_payload.get("node_type") is not None
            else None
        )
        if node_type is None and node_id is not None and workflow and node_id in workflow:
            wf_node = workflow[node_id]
            if isinstance(wf_node, Mapping) and wf_node.get("class_type"):
                node_type = str(wf_node["class_type"])

        raw_exc_msg = (
            str(exec_error_payload.get("exception_message", "ComfyUI execution failed"))
            if exec_error_payload
            else "ComfyUI workflow execution reported error status"
        )
        safe_exc_msg = redact_text(raw_exc_msg)
        stage = resolve_node_stage(
            node_id=node_id,
            node_type=node_type,
            exception_message=safe_exc_msg,
        )
        upstream_code = _extract_upstream_error_code(safe_exc_msg)

        details: dict[str, Any] = {
            "prompt_id": prompt_id,
            "node_id": node_id,
            "node_type": node_type,
            "exception_message": safe_exc_msg,
        }
        if upstream_code is not None:
            details["upstream_error_code"] = upstream_code

        raise OperatingError(
            code=ErrorCode.E6004_NODE_EXEC_FAILED,
            stage=stage,
            message=(
                f"ComfyUI node '{node_id or 'unknown'}' ({node_type or 'unknown'}) failed: "
                f"{safe_exc_msg}"
            ),
            retryable=True,
            details=redact_mapping(details),
        )

    def poll_until_done(
        self,
        prompt_id: str,
        *,
        poll_interval: float = 0.5,
        timeout: float | None = None,
        workflow: Mapping[str, Any] | None = None,
    ) -> ComfyUIExecutionResult:
        """Poll GET /history/{prompt_id} until workflow finishes, errors, or times out."""
        effective_timeout = timeout if timeout is not None else self._poll_timeout_sec
        started = self._clock_fn()

        while True:
            entry = self.get_history(prompt_id)
            if entry is not None:
                self._raise_if_execution_error(prompt_id, entry, workflow)
                status = entry.get("status")
                completed = False
                if isinstance(status, Mapping):
                    completed = bool(status.get("completed", False)) or (
                        str(status.get("status_str", "")).lower() == "success"
                    )
                elif entry.get("outputs"):
                    completed = True

                if completed:
                    raw_outputs = entry.get("outputs")
                    outputs = dict(raw_outputs) if isinstance(raw_outputs, Mapping) else {}
                    package_dir, meta_json_path = _extract_package_paths(outputs)
                    duration_ms = max(0, int((self._clock_fn() - started) * 1000))
                    _logger.info(
                        "ComfyUI prompt completed (prompt_id=%s, ms=%d)",
                        prompt_id,
                        duration_ms,
                        extra={"stage": PipelineStage.PUBLISH_PACKAGE.value},
                    )
                    return ComfyUIExecutionResult(
                        prompt_id=prompt_id,
                        status="completed",
                        outputs=outputs,
                        duration_ms=duration_ms,
                        package_dir=package_dir,
                        meta_json_path=meta_json_path,
                    )

            elapsed = self._clock_fn() - started
            if elapsed >= effective_timeout:
                raise OperatingError(
                    code=ErrorCode.E6005_COMFYUI_UNREACHABLE,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=(
                        f"Timed out waiting for ComfyUI prompt '{prompt_id}' "
                        f"after {effective_timeout:.1f}s"
                    ),
                    retryable=True,
                    details={
                        "prompt_id": prompt_id,
                        "timeout_sec": effective_timeout,
                    },
                )

            if poll_interval > 0.0:
                remaining = max(0.0, effective_timeout - elapsed)
                self._sleep_fn(min(poll_interval, remaining))
