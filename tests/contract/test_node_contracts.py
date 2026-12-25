"""Contract snapshot and security invariant tests for all CS* ComfyUI custom nodes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import comfyui_course_shorts
import operating.nodes as operating_nodes

SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "nodes_contract.snapshot.json"

FORBIDDEN_SECRET_WIDGET_TOKENS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "authorization",
    "private_key",
)

CATEGORY_PATTERN = re.compile(r"^CourseShorts/\d{2}_[A-Za-z]+$")


def _normalize_json_value(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_normalize_json_value(item) for item in value]
    if isinstance(value, list):
        return [_normalize_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _normalize_json_value(v) for k, v in value.items()}
    return value


def _load_snapshot() -> dict[str, Any]:
    return json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))


def test_node_registries_match_snapshot_and_use_cs_prefix() -> None:
    snapshot = _load_snapshot()
    expected_names = set(snapshot["nodes"].keys())

    assert set(operating_nodes.NODE_CLASS_MAPPINGS.keys()) == expected_names
    assert set(comfyui_course_shorts.NODE_CLASS_MAPPINGS.keys()) == expected_names
    assert set(operating_nodes.NODE_DISPLAY_NAME_MAPPINGS.keys()) == expected_names
    assert set(comfyui_course_shorts.NODE_DISPLAY_NAME_MAPPINGS.keys()) == expected_names

    for node_name in expected_names:
        assert node_name.startswith("CS"), f"Node '{node_name}' must use CS prefix"
        assert (
            operating_nodes.NODE_CLASS_MAPPINGS[node_name]
            is comfyui_course_shorts.NODE_CLASS_MAPPINGS[node_name]
        )


def test_every_node_matches_frozen_contract_snapshot() -> None:
    snapshot = _load_snapshot()
    nodes_spec: dict[str, Any] = snapshot["nodes"]

    for node_name, expected in nodes_spec.items():
        node_cls = operating_nodes.NODE_CLASS_MAPPINGS[node_name]

        actual_category = node_cls.CATEGORY
        assert actual_category == expected["category"]
        assert CATEGORY_PATTERN.fullmatch(actual_category), (
            f"{node_name}.CATEGORY '{actual_category}' violates CourseShorts/<NN_Stage> format"
        )
        actual_function = node_cls.FUNCTION
        assert actual_function == expected["function"]
        assert callable(getattr(node_cls, actual_function, None))

        actual_inputs = _normalize_json_value(node_cls.INPUT_TYPES())
        assert actual_inputs == expected["input_types"], f"INPUT_TYPES mismatch for {node_name}"

        actual_return_types = _normalize_json_value(node_cls.RETURN_TYPES)
        assert actual_return_types == expected["return_types"], (
            f"RETURN_TYPES mismatch for {node_name}"
        )

        actual_return_names = _normalize_json_value(node_cls.RETURN_NAMES)
        assert actual_return_names == expected["return_names"], (
            f"RETURN_NAMES mismatch for {node_name}"
        )

        has_is_changed = callable(getattr(node_cls, "IS_CHANGED", None))
        assert has_is_changed is expected["has_is_changed"], (
            f"IS_CHANGED presence mismatch for {node_name}"
        )


def test_no_node_exposes_secret_or_credential_input_widgets() -> None:
    for node_name, node_cls in operating_nodes.NODE_CLASS_MAPPINGS.items():
        input_types = node_cls.INPUT_TYPES()
        for section in ("required", "optional", "hidden"):
            fields = input_types.get(section, {})
            for field_name in fields:
                lowered = field_name.lower()
                for forbidden in FORBIDDEN_SECRET_WIDGET_TOKENS:
                    assert forbidden not in lowered, (
                        f"Node {node_name} exposes forbidden secret widget '{field_name}'"
                    )
