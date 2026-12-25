"""AST-based architecture import boundary enforcement tests."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "operating"

COMFYUI_FORBIDDEN_ROOTS: frozenset[str] = frozenset(
    {
        "comfy",
        "comfy_extras",
        "folder_paths",
        "nodes",
        "server",
    }
)

# Exact allowlist of internal `operating.*` prefixes per architectural layer.
LAYER_ALLOWED_INTERNAL: dict[str, tuple[str, ...]] = {
    "config": ("operating.config",),
    "core": ("operating.config", "operating.core"),
    "clients": ("operating.config", "operating.core.schemas", "operating.clients"),
    "nodes": ("operating.config", "operating.core", "operating.clients", "operating.nodes"),
    "batch": (
        "operating.config",
        "operating.core.schemas",
        "operating.core.workflow",
        "operating.core.cost",
        "operating.clients.comfyui",
        "operating.batch",
    ),
    "mcp": (
        "operating.config",
        "operating.core.schemas",
        "operating.core.compliance",
        "operating.core.workflow",
        "operating.core.hitl",
        "operating.clients.comfyui",
        "operating.clients.feishu",
        "operating.batch",
        "operating.mcp",
    ),
}

# Layers that must NEVER import ComfyUI runtime modules.
COMFYUI_FORBIDDEN_LAYERS: frozenset[str] = frozenset({"config", "core", "clients", "batch", "mcp"})


@dataclass(frozen=True)
class ImportViolation:
    """Single import boundary violation discovered by AST inspection."""

    filename: str
    lineno: int
    layer: str
    imported_module: str
    reason: str


def _matches_prefix(module_name: str, prefix: str) -> bool:
    return module_name == prefix or module_name.startswith(f"{prefix}.")


def _is_comfyui_module(module_name: str) -> bool:
    root = module_name.split(".", 1)[0]
    return root in COMFYUI_FORBIDDEN_ROOTS or root.startswith("comfy")


def _resolve_relative_import(current_module: str, level: int, module: str | None) -> str:
    if level <= 0:
        return module or ""
    parts = current_module.split(".")
    # Drop leaf module name unless current_module represents a package root
    base_parts = parts[:-level] if level <= len(parts) else []
    if module:
        return ".".join([*base_parts, module])
    return ".".join(base_parts)


def _extract_imported_modules(tree: ast.AST, current_module: str) -> list[tuple[int, str]]:
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            resolved_base = _resolve_relative_import(current_module, node.level, node.module)
            if not resolved_base:
                continue
            for alias in node.names:
                if alias.name == "*":
                    imports.append((node.lineno, resolved_base))
                else:
                    imports.append((node.lineno, f"{resolved_base}.{alias.name}"))
    return imports


def check_source_imports(
    layer: str,
    source_code: str,
    filename: str = "<memory>",
    current_module: str | None = None,
) -> list[ImportViolation]:
    """Validate that source code in `layer` complies with project layer boundaries."""
    if layer not in LAYER_ALLOWED_INTERNAL:
        raise ValueError(f"Unknown architectural layer: {layer}")

    module_name = current_module or f"operating.{layer}._sample"
    tree = ast.parse(source_code, filename=filename)
    allowed_internal = LAYER_ALLOWED_INTERNAL[layer]
    violations: list[ImportViolation] = []

    for lineno, target in _extract_imported_modules(tree, module_name):
        if layer in COMFYUI_FORBIDDEN_LAYERS and _is_comfyui_module(target):
            violations.append(
                ImportViolation(
                    filename=filename,
                    lineno=lineno,
                    layer=layer,
                    imported_module=target,
                    reason=f"Layer '{layer}' is forbidden from importing ComfyUI module '{target}'",
                )
            )
            continue

        if target.startswith("operating."):
            is_allowed = any(_matches_prefix(target, prefix) for prefix in allowed_internal)
            if not is_allowed:
                violations.append(
                    ImportViolation(
                        filename=filename,
                        lineno=lineno,
                        layer=layer,
                        imported_module=target,
                        reason=(
                            f"Layer '{layer}' is not permitted to import internal module '{target}'"
                        ),
                    )
                )

    return violations


def test_import_checker_blocks_forbidden_imports() -> None:
    forbidden_samples = [
        ("config", "from operating.core import schemas"),
        ("config", "import comfy.model_management"),
        ("core", "import comfy"),
        ("core", "import folder_paths"),
        ("core", "from operating.clients import ark"),
        ("clients", "from operating.core.media import ffmpeg_builder"),
        ("clients", "import nodes"),
        ("nodes", "from operating.batch import runner"),
        ("nodes", "from operating.mcp import server"),
        ("batch", "import operating.clients"),
        ("batch", "from operating.clients import ark"),
        ("batch", "from operating.core.media import subtitle_ass"),
        ("batch", "from operating.nodes import base"),
        ("mcp", "from operating.nodes import topic_node"),
        ("mcp", "from operating.core.media import ffmpeg_builder"),
        ("mcp", "from operating.clients import doubao_tts"),
    ]
    for layer, code in forbidden_samples:
        violations = check_source_imports(layer, code)
        assert violations, f"Expected violation for layer={layer!r}, code={code!r}"
        assert violations[0].lineno == 1


def test_import_checker_allows_valid_layer_imports() -> None:
    valid_samples = [
        (
            "config",
            "from pydantic_settings import BaseSettings\nfrom operating.config import errors",
        ),
        (
            "core",
            "from operating.config.errors import OperatingError\n"
            "from operating.core import schemas",
        ),
        (
            "clients",
            "from operating.config.settings import OperatingSettings\n"
            "from operating.core.schemas import TopicInput",
        ),
        ("nodes", "from operating.core import schemas\nfrom operating.clients import ark"),
        (
            "batch",
            "from operating.config import get_logger\n"
            "from operating.core.schemas import MetaRecord\n"
            "from operating.core.workflow import validator\n"
            "from operating.core.cost import estimate_cost\n"
            "from operating.clients import comfyui\n"
            "from operating.clients.comfyui import ComfyUIClient",
        ),
        (
            "mcp",
            "from operating.config import get_logger\n"
            "from operating.core.compliance import checker\n"
            "from operating.core.hitl import gates\n"
            "from operating.clients.comfyui import ComfyUIClient\n"
            "from operating.clients.feishu import FeishuClient\n"
            "from operating.batch import planner",
        ),
    ]
    for layer, code in valid_samples:
        violations = check_source_imports(layer, code)
        assert violations == [], f"Unexpected violations for layer={layer!r}: {violations}"


def test_real_source_tree_obeys_import_boundaries() -> None:
    all_violations: list[ImportViolation] = []
    for layer in LAYER_ALLOWED_INTERNAL:
        layer_dir = SRC_ROOT / layer
        if not layer_dir.is_dir():
            continue
        for py_file in sorted(layer_dir.rglob("*.py")):
            rel_parts = py_file.relative_to(SRC_ROOT.parent).with_suffix("").parts
            current_module = ".".join(rel_parts)
            source = py_file.read_text(encoding="utf-8")
            all_violations.extend(
                check_source_imports(
                    layer=layer,
                    source_code=source,
                    filename=str(py_file.relative_to(SRC_ROOT.parent.parent)),
                    current_module=current_module,
                )
            )
    assert all_violations == [], f"Architecture import violations found: {all_violations}"
