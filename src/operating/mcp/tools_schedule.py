"""MCP scheduling tools: Feishu approved-topic sync and ComfyUI HTTP-only batch dispatch."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from operating.batch.planner import MAX_BATCH_TOPICS, BatchManifest, BatchPlanner
from operating.batch.reporter import atomic_write_json
from operating.batch.runner import BatchRunner
from operating.clients.comfyui import ComfyUIClient
from operating.clients.feishu import FeishuClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_value, register_secrets
from operating.config.settings import OperatingSettings, load_runtime_settings

_REPO_ROOT = Path(__file__).resolve().parents[3]
_FORBIDDEN_WRITE_PARTS = frozenset({"src", "prompts", "workflows", "docker", ".git"})


def _resolve_safe_manifest_path(
    output_manifest_path: str,
    *,
    allowed_output_root: Path | None,
) -> Path:
    """Resolve and constrain manifest output path inside allowed directory boundaries."""
    cleaned = output_manifest_path.strip()
    if not cleaned:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="output_manifest_path must be a non-empty file path",
            retryable=False,
        )

    raw = Path(cleaned)
    if ".." in raw.parts:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"output_manifest_path must not contain '..' traversal: {cleaned!r}",
            retryable=False,
            details={"output_manifest_path": cleaned},
        )

    if allowed_output_root is not None:
        base_root = allowed_output_root.resolve()
        resolved = (raw if raw.is_absolute() else base_root / raw).resolve()
        if not resolved.is_relative_to(base_root) or resolved == base_root:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=(
                    f"output_manifest_path escapes allowed output directory '{base_root}': "
                    f"{cleaned!r}"
                ),
                retryable=False,
                details={"output_manifest_path": cleaned},
            )
        rel_parts = resolved.relative_to(base_root).parts
        if any(part in _FORBIDDEN_WRITE_PARTS for part in rel_parts) or resolved.name.startswith(
            ".env"
        ):
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"output_manifest_path targets a protected path: {cleaned!r}",
                retryable=False,
                details={"output_manifest_path": cleaned},
            )
        return resolved

    # Production default: allow writes strictly inside repo outputs/ or tmp/.
    allowed_dirs = ((_REPO_ROOT / "outputs").resolve(), (_REPO_ROOT / "tmp").resolve())
    resolved = (raw if raw.is_absolute() else _REPO_ROOT / raw).resolve()
    if not any(
        resolved.is_relative_to(root_dir) and resolved != root_dir for root_dir in allowed_dirs
    ):
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message=(f"output_manifest_path must reside inside 'outputs/' or 'tmp/': {cleaned!r}"),
            retryable=False,
            details={"output_manifest_path": cleaned},
        )
    return resolved


def handle_sync_approved_topics(
    *,
    batch_id: str,
    output_manifest_path: str,
    limit: int = 20,
    batch_seed: int = 20261225,
    settings: OperatingSettings | None = None,
    feishu_client: FeishuClient | None = None,
    workflow_path: str = "workflows/course_short_v1_api.json",
    output_root: str = "outputs",
    allowed_output_root: Path | None = None,
) -> dict[str, Any]:
    """Fetch human-approved topics from official Feishu API and write a validated BatchManifest."""
    active_settings = settings if settings is not None else load_runtime_settings()
    register_secrets(active_settings.all_secret_values())

    target = _resolve_safe_manifest_path(
        output_manifest_path,
        allowed_output_root=allowed_output_root,
    )

    bounded_limit = max(1, min(limit, MAX_BATCH_TOPICS))
    owns_client = False
    client = feishu_client
    if client is None:
        client = FeishuClient(active_settings)
        owns_client = True

    try:
        topics = client.fetch_approved_topics(limit=bounded_limit)
    finally:
        if owns_client:
            client.close()

    selected_topics = topics[:bounded_limit]
    if not selected_topics:
        raise OperatingError(
            code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="No human-approved topics returned from Feishu Bitable",
            retryable=False,
            details={"batch_id": batch_id},
        )

    manifest = BatchManifest(
        batch_id=batch_id,
        batch_seed=batch_seed,
        workflow_path=workflow_path,
        output_root=output_root,
        topics=selected_topics,
    )
    atomic_write_json(manifest.model_dump(mode="json"), target)

    return redact_value(
        {
            "batch_id": manifest.batch_id,
            "manifest_path": str(target),
            "approved_count": len(manifest.topics),
            "topic_ids": [topic.topic_id for topic in manifest.topics],
        }
    )


def handle_dispatch_batch(
    *,
    manifest_path: str,
    dry_run: bool = True,
    resume: bool = False,
    rerun_failed: bool = False,
    max_concurrency: int = 2,
    settings: OperatingSettings | None = None,
    comfyui_client: ComfyUIClient | None = None,
) -> dict[str, Any]:
    """Plan or dispatch a validated BatchManifest strictly via ComfyUI HTTP API."""
    active_settings = settings if settings is not None else load_runtime_settings()
    register_secrets(active_settings.all_secret_values())

    planner = BatchPlanner(active_settings)
    plan, template_workflow = planner.build_plan_from_file(manifest_path)

    if dry_run:
        return redact_value(
            {
                "dry_run": True,
                "batch_id": plan.batch_id,
                "total_items": len(plan.items),
                "estimated_unit_cost_cny": plan.estimated_unit_cost_cny,
                "estimated_total_cost_cny": plan.estimated_total_cost_cny,
                "daily_budget_cny": plan.daily_budget_cny,
                "workflow_validation": plan.workflow_report.model_dump(mode="json"),
                "items": [
                    {
                        "task_id": item.task_id,
                        "topic_id": item.topic_id,
                        "base_seed": item.base_seed,
                        "package_dir": item.package_dir,
                    }
                    for item in plan.items
                ],
            }
        )

    owns_client = False
    client = comfyui_client
    if client is None:
        client = ComfyUIClient(active_settings, max_concurrency=max(1, max_concurrency))
        owns_client = True

    try:
        runner = BatchRunner(client, settings=active_settings)
        _, summary = runner.run(
            plan,
            template_workflow,
            max_concurrency=max(1, max_concurrency),
            resume=resume,
            rerun_failed=rerun_failed,
        )
    finally:
        if owns_client:
            client.close()

    payload = summary.model_dump(mode="json")
    payload["dry_run"] = False
    return redact_value(payload)
