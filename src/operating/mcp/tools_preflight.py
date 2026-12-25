"""MCP read-only preflight tool: env booleans, workflow static check, ComfyUI health, topic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import SecretStr, ValidationError

from operating.batch.planner import default_node_specs, node_specs_from_object_info
from operating.clients.comfyui import ComfyUIClient
from operating.config.errors import OperatingError
from operating.config.redaction import redact_value, register_secrets
from operating.config.settings import OperatingSettings, load_runtime_settings
from operating.core.compliance import ForbiddenWordChecker
from operating.core.schemas import validate_approved_topic
from operating.core.workflow import validate_workflow

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_RULESET_PATH = _REPO_ROOT / "prompts" / "compliance" / "v1.0.0.json"


def _build_env_configured_map(settings: OperatingSettings) -> dict[str, bool]:
    configured: dict[str, bool] = {}
    for env_name in sorted(OperatingSettings.env_field_names()):
        val = getattr(settings, env_name.lower())
        if isinstance(val, SecretStr):
            configured[env_name] = bool(val.get_secret_value().strip())
        elif isinstance(val, str):
            configured[env_name] = bool(val.strip())
        else:
            configured[env_name] = val is not None
    return configured


def handle_preflight_check(
    *,
    workflow_path: str,
    topic_json: str | None = None,
    settings: OperatingSettings | None = None,
    comfyui_client: ComfyUIClient | None = None,
    ruleset_path: Path | None = None,
) -> dict[str, Any]:
    """Perform read-only environment, workflow, ComfyUI health, and optional topic preflight."""
    active_settings = settings if settings is not None else load_runtime_settings()
    register_secrets(active_settings.all_secret_values())

    env_configured = _build_env_configured_map(active_settings)

    # ComfyUI health check (non-fatal diagnostic so preflight remains informative offline).
    owns_client = False
    client = comfyui_client
    if client is None:
        client = ComfyUIClient(active_settings, request_timeout_sec=5.0)
        owns_client = True

    comfyui_health: dict[str, Any]
    live_specs = None
    try:
        stats = client.health_check()
        comfyui_health = {
            "reachable": True,
            "base_url": client.base_url,
            "system": stats.get("system", {}),
        }
        try:
            obj_info = client.get_object_info()
            parsed_specs = node_specs_from_object_info(obj_info)
            if parsed_specs:
                live_specs = parsed_specs
        except OperatingError:
            live_specs = None
    except OperatingError as exc:
        comfyui_health = {
            "reachable": False,
            "base_url": client.base_url,
            "error": exc.to_dict(),
        }
    finally:
        if owns_client:
            client.close()

    # When live ComfyUI /object_info is available, validate strictly against live specs only
    # so missing CS* custom nodes are never masked by static defaults.
    if live_specs is not None:
        specs = live_specs
        validation_source = "live_comfyui"
    else:
        specs = default_node_specs()
        validation_source = "static_fallback"

    wf_file = Path(workflow_path)
    workflow_validation: dict[str, Any]
    try:
        if not wf_file.is_file():
            workflow_validation = {
                "passed": False,
                "validation_source": validation_source,
                "error_code": "E6001_WORKFLOW_INVALID",
                "message": f"Workflow file not found: {wf_file}",
            }
        else:
            raw_wf = json.loads(wf_file.read_text(encoding="utf-8"))
            report = validate_workflow(raw_wf, specs)
            workflow_validation = report.model_dump(mode="json")
            workflow_validation["validation_source"] = validation_source
    except (OSError, json.JSONDecodeError) as exc:
        workflow_validation = {
            "passed": False,
            "validation_source": validation_source,
            "error_code": "E6001_WORKFLOW_INVALID",
            "message": f"Invalid workflow JSON: {exc}",
        }
    except OperatingError as exc:
        workflow_validation = {
            "passed": False,
            "validation_source": validation_source,
            "error": exc.to_dict(),
        }

    # Optional topic approval & forbidden-word preflight.
    topic_preflight: dict[str, Any] | None = None
    if topic_json is not None and topic_json.strip():
        try:
            topic_payload = json.loads(topic_json)
            topic = validate_approved_topic(topic_payload)
            checker = ForbiddenWordChecker(ruleset_path or _DEFAULT_RULESET_PATH)
            violations = checker.scan_text(topic.title, field_path="title")
            topic_preflight = {
                "approved": True,
                "topic_id": topic.topic_id,
                "approved_by": topic.approved_by,
                "title_compliance_passed": len(violations) == 0,
                "violations": [v.model_dump(mode="json") for v in violations],
            }
        except (json.JSONDecodeError, ValidationError) as exc:
            topic_preflight = {
                "approved": False,
                "error_code": "E2002_SCHEMA_INVALID",
                "message": str(exc),
            }
        except OperatingError as exc:
            topic_preflight = {
                "approved": False,
                "error": exc.to_dict(),
            }

    return redact_value(
        {
            "env_configured": env_configured,
            "workflow_validation": workflow_validation,
            "comfyui_health": comfyui_health,
            "topic_preflight": topic_preflight,
        }
    )
