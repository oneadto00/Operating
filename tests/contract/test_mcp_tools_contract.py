"""Contract tests enforcing the exact 7-tool MCP whitelist and forbidden-tool bans."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from operating.mcp.server import create_mcp_server, list_registered_tool_specs

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "mcp_tools.schema.json"


def _load_contract() -> dict[str, Any]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def test_mcp_server_registers_exact_7_whitelisted_tools_and_schemas() -> None:
    contract = _load_contract()
    expected_by_name = {entry["name"]: entry for entry in contract["tools"]}
    assert len(expected_by_name) == 7

    server = create_mcp_server()
    registered = list_registered_tool_specs(server)
    actual_by_name = {entry["name"]: entry for entry in registered}

    assert set(actual_by_name.keys()) == set(expected_by_name.keys())

    for name, expected in expected_by_name.items():
        actual = actual_by_name[name]
        assert sorted(actual["required_args"]) == sorted(expected["required_args"]), (
            f"Required args mismatch for MCP tool '{name}'"
        )
        assert sorted(actual["optional_args"]) == sorted(expected["optional_args"]), (
            f"Optional args mismatch for MCP tool '{name}'"
        )


def test_mcp_server_exposes_zero_forbidden_publish_or_mutation_tools() -> None:
    contract = _load_contract()
    forbidden_patterns: list[str] = contract["forbidden_tool_patterns"]

    server = create_mcp_server()
    registered = list_registered_tool_specs(server)
    names = [entry["name"].lower() for entry in registered]

    for name in names:
        for pattern in forbidden_patterns:
            assert pattern not in name, f"Forbidden MCP tool pattern '{pattern}' found in '{name}'"
