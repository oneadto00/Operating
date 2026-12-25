"""Antigravity MCP server package for preflight, ComfyUI HTTP scheduling, eval, and HITL."""

from operating.mcp.server import create_mcp_server, list_registered_tool_specs, main
from operating.mcp.tools_eval import handle_evaluate_batch
from operating.mcp.tools_hitl import (
    handle_apply_approved_diff,
    handle_propose_template_diff,
    handle_record_human_review,
)
from operating.mcp.tools_preflight import handle_preflight_check
from operating.mcp.tools_schedule import handle_dispatch_batch, handle_sync_approved_topics

__all__ = [
    "create_mcp_server",
    "handle_apply_approved_diff",
    "handle_dispatch_batch",
    "handle_evaluate_batch",
    "handle_preflight_check",
    "handle_propose_template_diff",
    "handle_record_human_review",
    "handle_sync_approved_topics",
    "list_registered_tool_specs",
    "main",
]
