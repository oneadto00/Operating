"""Official Feishu Open API client for approved topic loading and human review writeback."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.clients.base import ClientTelemetry, RateLimiter, ResilientHttpClient, RetryPolicy
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import register_secrets
from operating.config.settings import OperatingSettings
from operating.core.schemas import ApprovedTopic, RejectionRecord

_logger = get_logger(__name__)


class FeishuReviewUpdate(BaseModel):
    """Human final-review update payload synced back to Feishu Bitable."""

    model_config = ConfigDict(extra="forbid")

    record_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    review_status: Literal["pending_review", "approved_for_publish", "rejected"]
    meta_summary: str = Field(min_length=1)
    rejection_record: RejectionRecord | None = None


class FeishuSyncResult(BaseModel):
    """Typed confirmation returned after writing review status back to Feishu."""

    model_config = ConfigDict(extra="forbid")

    record_id: str = Field(min_length=1)
    updated: bool
    telemetry: ClientTelemetry


class FeishuClient:
    """Rate-limited official Feishu Open API client for HITL topics and reviews."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        base_url: str = "https://open.feishu.cn/open-apis",
        max_requests_per_sec: float = 5.0,
        transport: httpx.BaseTransport | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        register_secrets(settings.all_secret_values())
        self._app_secret = settings.require_secret(
            "FEISHU_APP_SECRET",
            stage=PipelineStage.TOPIC_LOAD,
        )
        required_plain = (
            ("FEISHU_APP_ID", settings.feishu_app_id),
            ("FEISHU_BITABLE_APP_TOKEN", settings.feishu_bitable_app_token),
            ("FEISHU_TOPICS_TABLE_ID", settings.feishu_topics_table_id),
            ("FEISHU_REVIEWS_TABLE_ID", settings.feishu_reviews_table_id),
        )
        for env_name, val in required_plain:
            if not val:
                raise OperatingError(
                    code=ErrorCode.E1001_ENV_MISSING,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=f"Required environment variable '{env_name}' is not set",
                    retryable=False,
                    details={"env_var": env_name},
                )

        self._app_id = str(settings.feishu_app_id)
        self._bitable_app_token = str(settings.feishu_bitable_app_token)
        self._topics_table_id = str(settings.feishu_topics_table_id)
        self._reviews_table_id = str(settings.feishu_reviews_table_id)
        self._clock_fn = clock_fn or time.monotonic
        self._tenant_token: str | None = None
        self._token_expires_at: float = 0.0

        capped_rps = min(max_requests_per_sec, 5.0)
        rate_limiter = RateLimiter(
            max_requests_per_sec=capped_rps,
            clock_fn=self._clock_fn,
            sleep_fn=sleep_fn,
        )
        self._http = ResilientHttpClient(
            service="feishu_open_api",
            stage=PipelineStage.TOPIC_LOAD,
            base_url=base_url.rstrip("/"),
            timeout_sec=15.0,
            max_concurrency=settings.operating_max_concurrency,
            retry_policy=retry_policy,
            rate_limiter=rate_limiter,
            transport=transport,
            sleep_fn=sleep_fn,
            default_headers={"Content-Type": "application/json"},
        )

    def close(self) -> None:
        """Close underlying HTTP client."""
        self._http.close()

    def _get_tenant_access_token(self) -> str:
        now = self._clock_fn()
        if self._tenant_token is not None and now < self._token_expires_at - 60.0:
            return self._tenant_token

        payload, _ = self._http.request_json(
            "POST",
            "/auth/v3/tenant_access_token/internal",
            json_body={
                "app_id": self._app_id,
                "app_secret": self._app_secret,
            },
            stage=PipelineStage.TOPIC_LOAD,
        )
        if payload.get("code") != 0:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Feishu tenant_access_token error: {payload.get('msg', 'unknown')}",
                retryable=False,
            )

        token = payload.get("tenant_access_token")
        if not isinstance(token, str) or not token.strip():
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TOPIC_LOAD,
                message="Feishu auth response missing 'tenant_access_token'",
                retryable=False,
            )
        expire_sec = float(payload.get("expire", 7200))
        register_secrets([token])
        self._tenant_token = token
        self._token_expires_at = self._clock_fn() + expire_sec
        return token

    def fetch_approved_topics(self, *, limit: int = 50) -> list[ApprovedTopic]:
        """Fetch Bitable topic records and return only human-approved ApprovedTopic entries."""
        token = self._get_tenant_access_token()
        payload, _ = self._http.request_json(
            "GET",
            f"/bitable/v1/apps/{self._bitable_app_token}/tables/{self._topics_table_id}/records",
            params={"page_size": max(1, min(limit, 500))},
            headers={"Authorization": f"Bearer {token}"},
            stage=PipelineStage.TOPIC_LOAD,
        )
        if payload.get("code") != 0:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Feishu Bitable query failed: {payload.get('msg', 'unknown')}",
                retryable=False,
            )

        data = payload.get("data")
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.TOPIC_LOAD,
                message="Feishu Bitable response missing 'data.items'",
                retryable=False,
            )

        approved_topics: list[ApprovedTopic] = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("fields"), dict):
                continue
            fields: dict[str, Any] = item["fields"]
            if fields.get("approval_status") != "approved":
                _logger.info(
                    "Skipping unapproved Feishu topic record (record_id=%s, status=%s)",
                    item.get("record_id"),
                    fields.get("approval_status"),
                    extra={"stage": PipelineStage.TOPIC_LOAD.value},
                )
                continue
            try:
                approved_topics.append(ApprovedTopic.model_validate(fields))
            except OperatingError as exc:
                if exc.code == ErrorCode.E2001_TOPIC_UNAPPROVED:
                    _logger.info(
                        "Skipping Feishu topic failing approval check (record_id=%s)",
                        item.get("record_id"),
                        extra={"stage": PipelineStage.TOPIC_LOAD.value},
                    )
                    continue
                raise
            except ValidationError as exc:
                raise OperatingError(
                    code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=f"Feishu approved topic failed schema validation: {exc}",
                    retryable=False,
                ) from exc

        return approved_topics

    def write_review_result(self, update: FeishuReviewUpdate) -> FeishuSyncResult:
        """Write human final-review status and optional rejection tags back to Feishu Bitable."""
        if update.review_status == "rejected" and update.rejection_record is None:
            raise OperatingError(
                code=ErrorCode.E8004_REJECTION_TAG_REQUIRED,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message="Rejected Feishu review updates require a RejectionRecord with tags",
                retryable=False,
                details={"record_id": update.record_id, "task_id": update.task_id},
            )

        token = self._get_tenant_access_token()
        fields: dict[str, Any] = {
            "task_id": update.task_id,
            "review_status": update.review_status,
            "meta_summary": update.meta_summary,
        }
        if update.rejection_record is not None:
            fields["reviewer_id"] = update.rejection_record.reviewer_id
            fields["reviewed_at"] = update.rejection_record.reviewed_at.isoformat()
            fields["rejection_tags"] = [tag.value for tag in update.rejection_record.tags]
            fields["rejection_comment"] = update.rejection_record.comment

        payload, telemetry = self._http.request_json(
            "PUT",
            (
                f"/bitable/v1/apps/{self._bitable_app_token}"
                f"/tables/{self._reviews_table_id}/records/{update.record_id}"
            ),
            json_body={"fields": fields},
            headers={"Authorization": f"Bearer {token}"},
            stage=PipelineStage.PUBLISH_PACKAGE,
        )
        if payload.get("code") != 0:
            raise OperatingError(
                code=ErrorCode.E3004_EXTERNAL_API_ERROR,
                stage=PipelineStage.PUBLISH_PACKAGE,
                message=f"Feishu review writeback failed: {payload.get('msg', 'unknown')}",
                retryable=False,
            )

        return FeishuSyncResult(
            record_id=update.record_id,
            updated=True,
            telemetry=telemetry,
        )
