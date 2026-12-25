"""Contract tests enforcing pinned ComfyUI/VHS commits, model locks, and Docker security."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from operating.config.redaction import SecretRedactor
from operating.core.schemas import validate_pinned_model_id

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "repro_locks.schema.json"
COMFYUI_LOCK_PATH = REPO_ROOT / "docker" / "comfyui.lock.json"
MODELS_LOCK_PATH = REPO_ROOT / "docker" / "models.lock.json"
DOCKERFILE_PATH = REPO_ROOT / "docker" / "Dockerfile"
COMPOSE_PATH = REPO_ROOT / "docker" / "docker-compose.yml"
DOCKERIGNORE_PATH = REPO_ROOT / ".dockerignore"
WORKFLOWS_DIR = REPO_ROOT / "workflows"

GIT_SHA_40_RE = re.compile(r"^[0-9a-f]{40}$")
PYTHON_VER_RE = re.compile(r"^3\.1[12]\.[0-9]+$")
UV_VER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
COPY_ENV_RE = re.compile(r"(?im)^\s*(?:COPY|ADD)\s+[^\n]*\.env(?:\s|$)")


def _load_json(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Required lock/contract file missing: {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_comfyui_lock_conforms_to_repro_contract_and_pins_40_char_shas() -> None:
    contract = _load_json(CONTRACT_PATH)
    comfy_schema = contract["$defs"]["comfyuiLock"]
    lock = _load_json(COMFYUI_LOCK_PATH)

    assert set(lock.keys()) == set(comfy_schema["required"])
    assert lock["schema_version"] == "1.0.0"

    base_image = str(lock["base_image"])
    assert base_image and not base_image.endswith(":latest")
    assert ":" in base_image or "@sha256:" in base_image

    assert PYTHON_VER_RE.fullmatch(str(lock["python_version"]))
    assert UV_VER_RE.fullmatch(str(lock["uv_version"]))
    assert str(lock["comfyui_repo"]).startswith("https://")
    assert GIT_SHA_40_RE.fullmatch(str(lock["comfyui_commit"]))

    custom_nodes = lock["custom_nodes"]
    assert isinstance(custom_nodes, list) and len(custom_nodes) >= 1

    node_required = set(comfy_schema["properties"]["custom_nodes"]["items"]["required"])
    node_names: set[str] = set()
    for node in custom_nodes:
        assert isinstance(node, dict)
        assert set(node.keys()) == node_required
        assert str(node["name"]).strip()
        assert str(node["repo"]).startswith("https://")
        assert GIT_SHA_40_RE.fullmatch(str(node["commit"]))
        node_names.add(str(node["name"]))

    assert "ComfyUI-VideoHelperSuite" in node_names


def test_models_lock_covers_all_workflow_models_with_zero_floating_aliases() -> None:
    contract = _load_json(CONTRACT_PATH)
    models_schema = contract["$defs"]["modelsLock"]
    entry_props = models_schema["properties"]["models"]["additionalProperties"]["properties"]
    allowed_providers = set(entry_props["provider"]["enum"])
    allowed_capabilities = set(entry_props["capability"]["enum"])
    allowed_units = set(entry_props["unit"]["enum"])

    lock = _load_json(MODELS_LOCK_PATH)
    assert set(lock.keys()) == set(models_schema["required"])
    assert lock["schema_version"] == "1.0.0"

    models = lock["models"]
    assert isinstance(models, dict) and len(models) >= 5
    for model_id, entry in models.items():
        validate_pinned_model_id(str(model_id))
        assert isinstance(entry, dict)
        assert set(entry.keys()) == {"provider", "capability", "unit", "unit_price_cny"}
        assert entry["provider"] in allowed_providers
        assert entry["capability"] in allowed_capabilities
        assert entry["unit"] in allowed_units
        assert isinstance(entry["unit_price_cny"], (int, float)) and entry["unit_price_cny"] >= 0

    workflow_files = sorted(WORKFLOWS_DIR.glob("*_api.json"))
    assert workflow_files, "Expected at least one workflows/*_api.json file"

    referenced_models: set[str] = set()
    for wf_path in workflow_files:
        wf = _load_json(wf_path)
        for node_def in wf.values():
            if not isinstance(node_def, dict):
                continue
            inputs = node_def.get("inputs", {})
            if isinstance(inputs, dict) and isinstance(inputs.get("model_id"), str):
                model_id = inputs["model_id"].strip()
                validate_pinned_model_id(model_id)
                referenced_models.add(model_id)

    assert referenced_models, "Expected workflow to reference pinned model IDs"
    missing = referenced_models - set(models.keys())
    assert not missing, f"Workflow models missing from docker/models.lock.json: {sorted(missing)}"


def test_dockerfile_compose_and_dockerignore_enforce_reproducibility_and_secret_safety() -> None:
    assert DOCKERFILE_PATH.is_file(), "Missing docker/Dockerfile"
    assert COMPOSE_PATH.is_file(), "Missing docker/docker-compose.yml"
    assert DOCKERIGNORE_PATH.is_file(), "Missing .dockerignore"

    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    compose_text = COMPOSE_PATH.read_text(encoding="utf-8")
    dockerignore_text = DOCKERIGNORE_PATH.read_text(encoding="utf-8")
    lock = _load_json(COMFYUI_LOCK_PATH)

    # Zero :latest tags and zero COPY/ADD .env in Dockerfile or compose.
    assert ":latest" not in dockerfile_text.lower()
    assert ":latest" not in compose_text.lower()
    assert COPY_ENV_RE.search(dockerfile_text) is None
    assert "uv sync --frozen" in dockerfile_text
    assert "uv export --frozen" in dockerfile_text
    assert "-c /tmp/uv-constraints.txt" in dockerfile_text
    assert "TORCH_VERSION=" in dockerfile_text
    assert "TORCHVISION_VERSION=" in dockerfile_text
    assert "TORCHAUDIO_VERSION=" in dockerfile_text
    assert "torch==${TORCH_VERSION}" in dockerfile_text
    assert "torchvision==${TORCHVISION_VERSION}" in dockerfile_text
    assert "torchaudio==${TORCHAUDIO_VERSION}" in dockerfile_text
    assert "requirements.txt" in dockerfile_text
    assert "fonts-noto-cjk" in dockerfile_text
    assert "ffmpeg" in dockerfile_text
    assert "libgl1" in dockerfile_text
    assert "COMFYUI_EXTRA_ARGS" in dockerfile_text
    assert "--cpu" in dockerfile_text
    assert "/app/outputs" in dockerfile_text and "${COMFYUI_DIR}/outputs" in dockerfile_text
    assert str(lock["base_image"]) in dockerfile_text
    assert "comfyui_course_shorts" in dockerfile_text

    # Runtime-only env_file and standard ComfyUI port in compose.
    assert "8188:8188" in compose_text
    assert "env_file" in compose_text
    assert "../.env" in compose_text

    # .dockerignore must exclude secrets and local runtime state.
    ignore_lines = {
        line.strip().rstrip("/")
        for line in dockerignore_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required_ignore in (".env", ".git", "outputs", "logs", "tmp", ".venv"):
        assert required_ignore in ignore_lines, (
            f".dockerignore missing required exclusion '{required_ignore}'"
        )

    # Zero secret tokens across all Docker assets.
    redactor = SecretRedactor()
    for label, text in (
        ("Dockerfile", dockerfile_text),
        ("docker-compose.yml", compose_text),
        (".dockerignore", dockerignore_text),
    ):
        assert not redactor.contains_secret(text), f"Secret pattern detected in {label}"
