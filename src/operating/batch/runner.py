"""Concurrent standalone batch scheduler driving ComfyUI strictly via HTTP API."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from operating.batch.planner import BatchItemPlan, BatchPlan
from operating.batch.reporter import (
    BatchItemState,
    BatchState,
    BatchSummary,
    build_batch_summary,
    load_batch_state,
    write_batch_state,
    write_batch_summary,
)
from operating.clients.comfyui import ComfyUIClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import redact_text
from operating.config.settings import OperatingSettings
from operating.core.schemas import MetaRecord
from operating.core.workflow import (
    WorkflowRuntimeParams,
    inject_runtime_params,
    validate_publish_package,
)

_logger = get_logger(__name__)


def _extract_meta_metrics(package_dir: Path) -> tuple[float, int, int, dict[str, int]]:
    meta_path = package_dir / "meta.json"
    meta = MetaRecord.model_validate_json(meta_path.read_text(encoding="utf-8"))
    per_stage_ms: dict[str, int] = {}
    for step in meta.steps:
        key = step.stage.value
        per_stage_ms[key] = per_stage_ms.get(key, 0) + step.duration_ms
    return meta.total_cost_cny, meta.total_duration_ms, meta.total_retries, per_stage_ms


class BatchRunner:
    """Execute planned batches via ComfyUI HTTP API with fault isolation and idempotent reruns."""

    def __init__(
        self,
        comfyui_client: ComfyUIClient,
        *,
        settings: OperatingSettings | None = None,
        poll_interval_sec: float = 0.25,
        poll_timeout_sec: float | None = None,
    ) -> None:
        self._comfyui = comfyui_client
        self._settings = settings
        self._poll_interval_sec = poll_interval_sec
        self._poll_timeout_sec = poll_timeout_sec

    def _package_is_valid(self, package_dir: Path) -> bool:
        try:
            validate_publish_package(package_dir)
        except OperatingError:
            return False
        return True

    def _init_or_merge_state(
        self,
        plan: BatchPlan,
        state_path: Path,
    ) -> BatchState:
        now = datetime.now(tz=UTC)
        existing = load_batch_state(state_path)
        if existing is not None and existing.batch_id == plan.batch_id:
            state = existing.model_copy(deep=True)
            state.updated_at = now
        else:
            state = BatchState(
                batch_id=plan.batch_id,
                started_at=now,
                updated_at=now,
                items={},
            )

        for item in plan.items:
            if item.task_id not in state.items:
                state.items[item.task_id] = BatchItemState(
                    task_id=item.task_id,
                    topic_id=item.topic_id,
                    base_seed=item.base_seed,
                    package_dir=item.package_dir,
                )
        return state

    def _select_items(
        self,
        plan: BatchPlan,
        state: BatchState,
        *,
        resume: bool,
        rerun_failed: bool,
        task_id: str | None,
    ) -> tuple[list[BatchItemPlan], int]:
        plan_by_id = {item.task_id: item for item in plan.items}
        if task_id is not None:
            if task_id not in plan_by_id:
                raise OperatingError(
                    code=ErrorCode.E7002_STAGE_RERUN_INVALID,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=(
                        f"Requested task_id '{task_id}' does not exist in batch '{plan.batch_id}'"
                    ),
                    retryable=False,
                    details={"batch_id": plan.batch_id, "task_id": task_id},
                )
            return [plan_by_id[task_id]], 0

        selected: list[BatchItemPlan] = []
        skipped_resumed = 0

        for item in plan.items:
            item_state = state.items[item.task_id]
            pkg_dir = Path(item_state.package_dir or item.package_dir)

            if rerun_failed:
                if item_state.status == "failed":
                    selected.append(item)
                elif item_state.status == "succeeded" and self._package_is_valid(pkg_dir):
                    skipped_resumed += 1
                else:
                    # Only failed items are re-dispatched under --rerun-failed.
                    skipped_resumed += 1
                continue

            if resume:
                if self._package_is_valid(pkg_dir):
                    cost_cny, dur_ms, meta_retries, per_stage = _extract_meta_metrics(pkg_dir)
                    item_state.status = "succeeded"
                    item_state.failed_stage = None
                    item_state.error_code = None
                    item_state.error_message = None
                    item_state.package_dir = str(pkg_dir)
                    item_state.cost_cny = cost_cny
                    item_state.duration_ms = dur_ms
                    item_state.retries = max(item_state.retries, meta_retries)
                    item_state.per_stage_ms = per_stage
                    skipped_resumed += 1
                    continue
                selected.append(item)
                continue

            selected.append(item)

        return selected, skipped_resumed

    def _execute_item(
        self,
        plan: BatchPlan,
        item: BatchItemPlan,
        template_workflow: Mapping[str, Any],
        state: BatchState,
        state_path: Path,
        lock: threading.Lock,
    ) -> None:
        with lock:
            item_state = state.items[item.task_id]
            item_state.status = "running"
            item_state.attempts += 1
            attempt_no = item_state.attempts
            state.updated_at = datetime.now(tz=UTC)
            write_batch_state(state, state_path)

        try:
            params = WorkflowRuntimeParams(
                topic=item.topic,
                task_id=item.task_id,
                batch_id=plan.batch_id,
                output_root=plan.output_root,
                base_seed=item.base_seed,
                bgm_audio_path=plan.bgm_audio_path,
            )
            runtime_workflow = inject_runtime_params(template_workflow, params)
            prompt_id = self._comfyui.submit_prompt(
                runtime_workflow,
                client_id=f"{plan.batch_id}:{item.task_id}",
            )
            exec_result = self._comfyui.poll_until_done(
                prompt_id,
                poll_interval=self._poll_interval_sec,
                timeout=self._poll_timeout_sec,
                workflow=runtime_workflow,
            )
            pkg_dir = (
                Path(exec_result.package_dir) if exec_result.package_dir else Path(item.package_dir)
            )
            validate_publish_package(pkg_dir)
            cost_cny, meta_duration_ms, meta_retries, per_stage_ms = _extract_meta_metrics(pkg_dir)

            with lock:
                item_state = state.items[item.task_id]
                item_state.status = "succeeded"
                item_state.comfyui_prompt_id = prompt_id
                item_state.failed_stage = None
                item_state.error_code = None
                item_state.error_message = None
                item_state.package_dir = str(pkg_dir)
                item_state.cost_cny = cost_cny
                item_state.duration_ms = meta_duration_ms or exec_result.duration_ms
                item_state.retries = meta_retries + max(0, attempt_no - 1)
                item_state.per_stage_ms = per_stage_ms
                state.updated_at = datetime.now(tz=UTC)
                write_batch_state(state, state_path)

            _logger.info(
                "Batch item succeeded (task_id=%s, prompt_id=%s, cost_cny=%.4f)",
                item.task_id,
                prompt_id,
                cost_cny,
                extra={"stage": PipelineStage.PUBLISH_PACKAGE.value, "task_id": item.task_id},
            )
        except OperatingError as exc:
            safe_msg = redact_text(exc.message)
            with lock:
                item_state = state.items[item.task_id]
                item_state.status = "failed"
                item_state.failed_stage = exc.stage
                item_state.error_code = exc.code
                item_state.error_message = safe_msg
                item_state.retries = max(item_state.retries, max(0, attempt_no - 1))
                state.updated_at = datetime.now(tz=UTC)
                write_batch_state(state, state_path)

            _logger.error(
                "Batch item failed (task_id=%s, stage=%s, code=%s): %s",
                item.task_id,
                exc.stage.value,
                exc.code.value,
                safe_msg,
                extra={
                    "stage": exc.stage.value,
                    "task_id": item.task_id,
                    "error_code": exc.code.value,
                },
            )
        except Exception as exc:  # noqa: BLE001
            safe_msg = redact_text(str(exc))
            with lock:
                item_state = state.items[item.task_id]
                item_state.status = "failed"
                item_state.failed_stage = PipelineStage.PUBLISH_PACKAGE
                item_state.error_code = ErrorCode.E6004_NODE_EXEC_FAILED
                item_state.error_message = safe_msg
                item_state.retries = max(item_state.retries, max(0, attempt_no - 1))
                state.updated_at = datetime.now(tz=UTC)
                write_batch_state(state, state_path)

            _logger.error(
                "Unexpected batch item failure (task_id=%s): %s",
                item.task_id,
                safe_msg,
                extra={
                    "stage": PipelineStage.PUBLISH_PACKAGE.value,
                    "task_id": item.task_id,
                    "error_code": ErrorCode.E6004_NODE_EXEC_FAILED.value,
                },
            )

    def run(
        self,
        plan: BatchPlan,
        template_workflow: Mapping[str, Any],
        *,
        max_concurrency: int | None = None,
        resume: bool = False,
        rerun_failed: bool = False,
        task_id: str | None = None,
    ) -> tuple[BatchState, BatchSummary]:
        """Run planned batch items via ComfyUI HTTP API and persist state and summary."""
        batch_dir = Path(plan.output_root) / plan.batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        state_path = batch_dir / "batch_state.json"
        summary_path = batch_dir / "batch_summary.json"

        state = self._init_or_merge_state(plan, state_path)
        selected_items, skipped_resumed = self._select_items(
            plan,
            state,
            resume=resume,
            rerun_failed=rerun_failed,
            task_id=task_id,
        )

        if selected_items:
            self._comfyui.health_check()

            default_workers = (
                self._settings.operating_max_concurrency if self._settings is not None else 2
            )
            workers = max(1, max_concurrency if max_concurrency is not None else default_workers)
            lock = threading.Lock()
            write_batch_state(state, state_path)

            with ThreadPoolExecutor(max_workers=min(workers, len(selected_items))) as executor:
                futures = [
                    executor.submit(
                        self._execute_item,
                        plan,
                        item,
                        template_workflow,
                        state,
                        state_path,
                        lock,
                    )
                    for item in selected_items
                ]
                for future in as_completed(futures):
                    future.result()
        else:
            write_batch_state(state, state_path)

        state.updated_at = datetime.now(tz=UTC)
        write_batch_state(state, state_path)
        summary = build_batch_summary(state, skipped_resumed=skipped_resumed)
        write_batch_summary(summary, summary_path)
        return state, summary


__all__ = ["BatchItemState", "BatchRunner", "BatchState", "BatchSummary"]
