#!/usr/bin/env python3
"""Verify reproducibility lockfiles, workflow model pinning, and Docker security invariants."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from operating.config.errors import ErrorCode, OperatingError, PipelineStage  # noqa: E402
from operating.config.redaction import SecretRedactor  # noqa: E402
from operating.core.schemas import validate_pinned_model_id  # noqa: E402

_GIT_SHA_40_RE = re.compile(r"^[0-9a-f]{40}$")
_PYTHON_VER_RE = re.compile(r"^3\.1[12]\.[0-9]+$")
_UV_VER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_COPY_ENV_RE = re.compile(r"(?im)^\s*(?:COPY|ADD)\s+[^\n]*\.env(?:\s|$)")

_ALLOWED_PROVIDERS = frozenset({"ark", "doubao_tts", "volc_visual"})
_ALLOWED_CAPABILITIES = frozenset({"script_llm", "image_gen", "video_gen", "tts", "visual_process"})
_ALLOWED_UNITS = frozenset({"1k_tokens", "image", "second", "1k_chars", "call"})


def _load_json_dict(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Required reproducibility file missing: {label} ({path})",
            retryable=False,
        )
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Invalid JSON in {label}: {exc}",
            retryable=False,
        ) from exc
    if not isinstance(parsed, dict):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"{label} root must be a JSON object",
            retryable=False,
        )
    return parsed


def verify_repro_locks(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Validate comfyui.lock.json, models.lock.json, workflows/*_api.json, and Docker configs."""
    comfy_lock_path = repo_root / "docker" / "comfyui.lock.json"
    models_lock_path = repo_root / "docker" / "models.lock.json"
    dockerfile_path = repo_root / "docker" / "Dockerfile"
    compose_path = repo_root / "docker" / "docker-compose.yml"
    dockerignore_path = repo_root / ".dockerignore"
    workflows_dir = repo_root / "workflows"

    comfy_lock = _load_json_dict(comfy_lock_path, "docker/comfyui.lock.json")
    expected_comfy_keys = {
        "schema_version",
        "base_image",
        "python_version",
        "uv_version",
        "comfyui_repo",
        "comfyui_commit",
        "custom_nodes",
    }
    if set(comfy_lock.keys()) != expected_comfy_keys or comfy_lock["schema_version"] != "1.0.0":
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="docker/comfyui.lock.json does not match required schema_version 1.0.0 keys",
            retryable=False,
        )

    base_image = str(comfy_lock["base_image"])
    if not base_image or base_image.lower().endswith(":latest"):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Floating or empty Docker base_image forbidden: {base_image!r}",
            retryable=False,
        )
    if not _PYTHON_VER_RE.fullmatch(str(comfy_lock["python_version"])):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Invalid pinned python_version: {comfy_lock['python_version']!r}",
            retryable=False,
        )
    if not _UV_VER_RE.fullmatch(str(comfy_lock["uv_version"])):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Invalid pinned uv_version: {comfy_lock['uv_version']!r}",
            retryable=False,
        )
    if not str(comfy_lock["comfyui_repo"]).startswith("https://"):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="comfyui_repo must be an https:// URL",
            retryable=False,
        )
    if not _GIT_SHA_40_RE.fullmatch(str(comfy_lock["comfyui_commit"])):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=(
                f"comfyui_commit must be a 40-char hex SHA, got {comfy_lock['comfyui_commit']!r}"
            ),
            retryable=False,
        )

    raw_nodes = comfy_lock["custom_nodes"]
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="comfyui.lock.json custom_nodes must be a non-empty list",
            retryable=False,
        )
    node_names: list[str] = []
    for node in raw_nodes:
        if not isinstance(node, dict) or set(node.keys()) != {"name", "repo", "commit"}:
            raise OperatingError(
                code=ErrorCode.E1003_MODEL_UNPINNED,
                stage=PipelineStage.TOPIC_LOAD,
                message="Invalid custom_nodes entry in docker/comfyui.lock.json",
                retryable=False,
            )
        if not str(node["repo"]).startswith("https://") or not _GIT_SHA_40_RE.fullmatch(
            str(node["commit"])
        ):
            raise OperatingError(
                code=ErrorCode.E1003_MODEL_UNPINNED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Custom node '{node['name']}' must pin https repo and 40-char SHA",
                retryable=False,
            )
        node_names.append(str(node["name"]))
    if "ComfyUI-VideoHelperSuite" not in node_names:
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="docker/comfyui.lock.json must lock ComfyUI-VideoHelperSuite",
            retryable=False,
        )

    models_lock = _load_json_dict(models_lock_path, "docker/models.lock.json")
    if set(models_lock.keys()) != {"schema_version", "models"} or (
        models_lock["schema_version"] != "1.0.0"
    ):
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="docker/models.lock.json schema mismatch",
            retryable=False,
        )
    models = models_lock["models"]
    if not isinstance(models, dict) or not models:
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="docker/models.lock.json must declare at least one pinned model",
            retryable=False,
        )
    for model_id, entry in models.items():
        validate_pinned_model_id(str(model_id), stage=PipelineStage.TOPIC_LOAD)
        if (
            not isinstance(entry, dict)
            or set(entry.keys()) != {"provider", "capability", "unit", "unit_price_cny"}
            or entry["provider"] not in _ALLOWED_PROVIDERS
            or entry["capability"] not in _ALLOWED_CAPABILITIES
            or entry["unit"] not in _ALLOWED_UNITS
            or not isinstance(entry["unit_price_cny"], (int, float))
            or entry["unit_price_cny"] < 0
        ):
            raise OperatingError(
                code=ErrorCode.E1003_MODEL_UNPINNED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Invalid model lock entry for '{model_id}'",
                retryable=False,
            )

    workflow_files = sorted(workflows_dir.glob("*_api.json"))
    if not workflow_files:
        raise OperatingError(
            code=ErrorCode.E6001_WORKFLOW_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message="No workflows/*_api.json files found to cross-check",
            retryable=False,
        )
    referenced_models: set[str] = set()
    for wf_path in workflow_files:
        wf_data = _load_json_dict(wf_path, str(wf_path.relative_to(repo_root)))
        for node_def in wf_data.values():
            if not isinstance(node_def, dict):
                continue
            inputs = node_def.get("inputs", {})
            if isinstance(inputs, dict) and isinstance(inputs.get("model_id"), str):
                pinned_id = validate_pinned_model_id(
                    inputs["model_id"],
                    stage=PipelineStage.TOPIC_LOAD,
                )
                referenced_models.add(pinned_id)
                if pinned_id not in models:
                    raise OperatingError(
                        code=ErrorCode.E1003_MODEL_UNPINNED,
                        stage=PipelineStage.TOPIC_LOAD,
                        message=(
                            f"Workflow model_id '{pinned_id}' is missing from "
                            "docker/models.lock.json"
                        ),
                        retryable=False,
                        details={"model_id": pinned_id},
                    )

    for required_file in (dockerfile_path, compose_path, dockerignore_path):
        if not required_file.is_file():
            raise OperatingError(
                code=ErrorCode.E1003_MODEL_UNPINNED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Required Docker file missing: {required_file.relative_to(repo_root)}",
                retryable=False,
            )

    dockerfile_text = dockerfile_path.read_text(encoding="utf-8")
    compose_text = compose_path.read_text(encoding="utf-8")
    dockerignore_text = dockerignore_path.read_text(encoding="utf-8")

    if ":latest" in dockerfile_text.lower() or ":latest" in compose_text.lower():
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message="Floating ':latest' image tag detected in Docker configuration",
            retryable=False,
        )
    if _COPY_ENV_RE.search(dockerfile_text) is not None:
        raise OperatingError(
            code=ErrorCode.E1002_SECRET_EXPOSED,
            stage=PipelineStage.TOPIC_LOAD,
            message="Dockerfile must never COPY or ADD .env into image layers",
            retryable=False,
        )
    required_dockerfile_tokens = (
        base_image,
        "uv sync --frozen",
        "uv export --frozen",
        "-c /tmp/uv-constraints.txt",
        "TORCH_VERSION=",
        "TORCHVISION_VERSION=",
        "TORCHAUDIO_VERSION=",
        "torch==${TORCH_VERSION}",
        "torchvision==${TORCHVISION_VERSION}",
        "torchaudio==${TORCHAUDIO_VERSION}",
    )
    missing_tokens = [tok for tok in required_dockerfile_tokens if tok not in dockerfile_text]
    if missing_tokens:
        raise OperatingError(
            code=ErrorCode.E1003_MODEL_UNPINNED,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Dockerfile missing pinned reproducibility token(s): {missing_tokens}",
            retryable=False,
        )

    ignore_entries = {
        line.strip().rstrip("/")
        for line in dockerignore_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for must_ignore in (".env", ".git", "outputs", "logs", "tmp", ".venv"):
        if must_ignore not in ignore_entries:
            raise OperatingError(
                code=ErrorCode.E1002_SECRET_EXPOSED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f".dockerignore missing required entry '{must_ignore}'",
                retryable=False,
            )

    redactor = SecretRedactor()
    for path_label, content in (
        ("docker/Dockerfile", dockerfile_text),
        ("docker/docker-compose.yml", compose_text),
        (".dockerignore", dockerignore_text),
    ):
        if redactor.contains_secret(content):
            raise OperatingError(
                code=ErrorCode.E1002_SECRET_EXPOSED,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Secret token pattern detected in {path_label}",
                retryable=False,
            )

    return {
        "passed": True,
        "base_image": base_image,
        "comfyui_commit": comfy_lock["comfyui_commit"],
        "custom_nodes_locked": node_names,
        "locked_model_count": len(models),
        "workflow_models_verified": sorted(referenced_models),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint verifying all reproducibility locks and Docker safety rules."""
    parser = argparse.ArgumentParser(
        description="Verify Operating reproducibility lockfiles and Docker configuration."
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root directory (defaults to current project root).",
    )
    args = parser.parse_args(argv)
    try:
        report = verify_repro_locks(Path(args.repo_root))
    except OperatingError as exc:
        sys.stderr.write(json.dumps({"passed": False, "error": exc.to_dict()}, indent=2) + "\n")
        return 1

    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
