"""Antigravity stdio MCP server exposing the exact 7-tool whitelisted governance surface."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from operating.clients.comfyui import ComfyUIClient
from operating.clients.feishu import FeishuClient
from operating.config.logging import configure_logging
from operating.config.settings import OperatingSettings, load_runtime_settings
from operating.mcp.tools_eval import handle_evaluate_batch
from operating.mcp.tools_hitl import (
    handle_apply_approved_diff,
    handle_propose_template_diff,
    handle_record_human_review,
)
from operating.mcp.tools_preflight import handle_preflight_check
from operating.mcp.tools_schedule import (
    handle_dispatch_batch,
    handle_sync_approved_topics,
)


def create_mcp_server(
    *,
    settings: OperatingSettings | None = None,
    comfyui_client: ComfyUIClient | None = None,
    feishu_client: FeishuClient | None = None,
    repo_root: Path | None = None,
    proposals_dir: Path | None = None,
    rejection_log_path: Path | None = None,
    gate_store_path: Path | None = None,
) -> FastMCP:
    """Create and configure the Operating FastMCP server with the exact 7 permitted tools."""
    mcp = FastMCP("operating")

    @mcp.tool(
        name="operating_preflight_check",
        description=(
            "Read-only preflight: env configured booleans (zero secrets), workflow static check, "
            "ComfyUI health, and optional topic approval/compliance check."
        ),
    )
    def operating_preflight_check(
        workflow_path: str,
        topic_json: str | None = None,
    ) -> dict[str, Any]:
        return handle_preflight_check(
            workflow_path=workflow_path,
            topic_json=topic_json,
            settings=settings,
            comfyui_client=comfyui_client,
        )

    @mcp.tool(
        name="operating_sync_approved_topics",
        description=(
            "Fetch human-approved topics via official rate-limited Feishu API and emit "
            "a validated BatchManifest JSON file."
        ),
    )
    def operating_sync_approved_topics(
        batch_id: str,
        output_manifest_path: str,
        limit: int = 20,
        batch_seed: int = 20261225,
    ) -> dict[str, Any]:
        return handle_sync_approved_topics(
            batch_id=batch_id,
            output_manifest_path=output_manifest_path,
            limit=limit,
            batch_seed=batch_seed,
            settings=settings,
            feishu_client=feishu_client,
            allowed_output_root=repo_root,
        )

    @mcp.tool(
        name="operating_dispatch_batch",
        description=(
            "Dispatch a validated BatchManifest ONLY via ComfyUI HTTP API "
            "(defaults to dry_run=true to prevent unintended API spend)."
        ),
    )
    def operating_dispatch_batch(
        manifest_path: str,
        dry_run: bool = True,
        resume: bool = False,
        rerun_failed: bool = False,
        max_concurrency: int = 2,
    ) -> dict[str, Any]:
        return handle_dispatch_batch(
            manifest_path=manifest_path,
            dry_run=dry_run,
            resume=resume,
            rerun_failed=rerun_failed,
            max_concurrency=max_concurrency,
            settings=settings,
            comfyui_client=comfyui_client,
        )

    @mcp.tool(
        name="operating_evaluate_batch",
        description=(
            "Aggregate batch_summary.json, meta.json, QC pass rates, cost CNY, "
            "and rejection tag analytics."
        ),
    )
    def operating_evaluate_batch(
        batch_dir: str,
        rejection_log_path: str | None = None,
    ) -> dict[str, Any]:
        return handle_evaluate_batch(
            batch_dir=batch_dir,
            rejection_log_path=rejection_log_path,
        )

    @mcp.tool(
        name="operating_record_human_review",
        description=(
            "Record verified human final review decision (approved_for_publish or rejected "
            "with mandatory rejection tags) and optional Feishu sync."
        ),
    )
    def operating_record_human_review(
        task_id: str,
        reviewer_id: str,
        actor_role: str,
        decision: str,
        rejection_tags: list[str] | None = None,
        comment: str = "",
        feishu_record_id: str | None = None,
    ) -> dict[str, Any]:
        return handle_record_human_review(
            task_id=task_id,
            reviewer_id=reviewer_id,
            actor_role=actor_role,
            decision=decision,
            rejection_tags=rejection_tags,
            comment=comment,
            feishu_record_id=feishu_record_id,
            settings=settings,
            feishu_client=feishu_client,
            gate_store_path=gate_store_path,
            rejection_log_path=rejection_log_path,
            outputs_root=(repo_root / "outputs" if repo_root is not None else None),
        )

    @mcp.tool(
        name="operating_propose_template_diff",
        description=(
            "Generate a unified diff proposal for a file under prompts/ without mutating it."
        ),
    )
    def operating_propose_template_diff(
        target_rel_path: str,
        proposed_content: str,
        rationale: str,
        related_rejection_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        return handle_propose_template_diff(
            target_rel_path=target_rel_path,
            proposed_content=proposed_content,
            rationale=rationale,
            related_rejection_tags=related_rejection_tags,
            repo_root=repo_root,
            proposals_dir=proposals_dir,
        )

    @mcp.tool(
        name="operating_apply_approved_diff",
        description=(
            "Apply a pending template diff proposal ONLY after verified human approval "
            "and matching base sha256."
        ),
    )
    def operating_apply_approved_diff(
        proposal_id: str,
        reviewer_id: str,
        actor_role: str,
    ) -> dict[str, Any]:
        return handle_apply_approved_diff(
            proposal_id=proposal_id,
            reviewer_id=reviewer_id,
            actor_role=actor_role,
            repo_root=repo_root,
            proposals_dir=proposals_dir,
        )

    return mcp


def list_registered_tool_specs(server: FastMCP | None = None) -> list[dict[str, Any]]:
    """Inspect registered FastMCP tool names and argument schemas for contract verification."""
    active_server = server if server is not None else create_mcp_server()
    tools = asyncio.run(active_server.list_tools())
    specs: list[dict[str, Any]] = []
    for tool in tools:
        schema = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
        properties = schema.get("properties", {})
        prop_names = set(properties.keys()) if isinstance(properties, dict) else set()
        raw_required = schema.get("required", [])
        required_set = set(raw_required) if isinstance(raw_required, list) else set()
        optional_set = prop_names - required_set
        specs.append(
            {
                "name": tool.name,
                "description": tool.description or "",
                "required_args": sorted(required_set),
                "optional_args": sorted(optional_set),
                "input_schema": schema,
            }
        )
    return specs


def main() -> None:
    """Launch the Operating MCP stdio server with JSONL logs routed exclusively to stderr."""
    active_settings = load_runtime_settings()
    configure_logging(
        level=active_settings.operating_log_level,
        stream=sys.stderr,
        secrets=active_settings.all_secret_values(),
    )
    server = create_mcp_server(settings=active_settings)
    server.run(transport="stdio")
